import io
import logging
from tempfile import TemporaryFile
from typing import BinaryIO

from asgiref.sync import async_to_sync
from PIL import Image

from platforms.base import MediaType
from platforms.registry import get_client

log = logging.getLogger(__name__)


def apply_logo(image_bytes: bytes, logo_file: str | BinaryIO, position: str,
               scale: float = 0.18, margin: float = 0.025) -> bytes:
    with Image.open(io.BytesIO(image_bytes)) as image:
        base = image.convert("RGBA")
    with Image.open(logo_file) as image:
        logo = image.convert("RGBA")
    w = max(1, int(base.width * scale))
    h = max(1, int(logo.height * w / logo.width))
    logo = logo.resize((w, h), Image.LANCZOS)
    m = int(base.width * margin)
    horiz = "l" if position in ("tl", "bl") else "r" if position in ("tr", "br") else "c"
    vert = "t" if position in ("tl", "tr") else "b" if position in ("bl", "br") else "c"
    x = {"l": m, "r": base.width - w - m, "c": (base.width - w) // 2}[horiz]
    y = {"t": m, "b": base.height - h - m, "c": (base.height - h) // 2}[vert]
    base.alpha_composite(logo, (max(0, min(x, base.width - w)), max(0, min(y, base.height - h))))
    out = io.BytesIO()
    base.convert("RGB").save(out, "JPEG", quality=92)
    return out.getvalue()


def prepare_item(ctx, dest_client, media_type: MediaType, file_id: str, image_index: int = 1, stack=None):
    """Bytes (cross-bot, or logo needed) or the file_id itself (same bot, nothing to change)."""
    rule = ctx.rule
    src, dst = rule.source, rule.destination
    branding = getattr(dst, "branding", None)
    account_source = ctx.msg.source_mode == src.SourceMode.TELEGRAM_ACCOUNT
    bale_preview = ctx.msg.source_mode == src.SourceMode.BALE_PUBLIC
    eitaa_preview = ctx.msg.source_mode == src.SourceMode.EITAA_PUBLIC
    is_photo = media_type == MediaType.PHOTO
    wants_logo = bool(is_photo and branding and branding.apply_logo and branding.logo)
    source_branding = getattr(src, "branding", None) if is_photo and not account_source else None
    references = list(source_branding.logo_references()) if source_branding else []
    same_bot = not (account_source or bale_preview or eitaa_preview) and src.bot_id == dst.bot_id
    if same_bot and not (wants_logo or references):
        return file_id
    output = stack.enter_context(TemporaryFile()) if stack is not None else None
    options = {"output": output} if output is not None else {}
    try:
        if account_source:
            from platforms.telegram.account import download_media

            data = async_to_sync(download_media)(src.external_id, ctx.msg.chat_id, file_id, **options)
        elif bale_preview:
            from platforms.bale.public_preview import download_media

            data = download_media(file_id, **options)
        elif eitaa_preview:
            from platforms.eitaa.public_preview import download_media

            data = download_media(file_id, **options)
        else:
            src_client = dest_client if same_bot else get_client(src.bot.platform, src.bot.token)
            if output is None:
                data = src_client.download_file(file_id)
            else:
                src_client.download_file_to(file_id, output)
    except Exception:
        if same_bot and not wants_logo:
            log.exception("Photo unavailable for logo detection")
            return file_id
        raise
    if output is not None:
        output.seek(0)
        if not (wants_logo or references):
            return output
        data = output.read()
    if references:
        try:
            from intelligence.logos import find_logos

            ctx.logo_matches.extend(
                {"image": image_index, **match} for match in find_logos(data, references)
            )
        except Exception:
            log.exception("Logo detection failed")
    if wants_logo:
        try:
            with branding.logo.storage.open(branding.logo.name, "rb") as logo:
                data = apply_logo(data, logo, branding.logo_position)
        except Exception:
            log.exception("logo overlay failed; sending original image")
    if same_bot and not wants_logo:
        return file_id
    if output is not None:
        if wants_logo:
            output.seek(0)
            output.write(data)
            output.truncate()
        output.seek(0)
        return output
    return data
