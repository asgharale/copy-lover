import io
import logging
from tempfile import TemporaryFile

from asgiref.sync import async_to_sync
from PIL import Image, ImageOps

from intelligence.caption_media import MAX_BYTES, matching_filter
from platforms.base import MediaType
from ..context import Skip
from platforms.registry import get_client

log = logging.getLogger(__name__)


def _read_logo(field, size):
    with field.storage.open(field.name, "rb") as file, Image.open(file) as image:
        image.thumbnail((size, size), Image.Resampling.LANCZOS)
        ImageOps.exif_transpose(image, in_place=True)
        logo = image.convert("RGBA")
        bounds = logo.getchannel("A").point(lambda v: 255 if v >= 16 else 0).getbbox()
        return logo.crop(bounds) if bounds else logo


def apply_logo(image_bytes, branding, matches, masks, scale=0.18, margin=0.025):
    with Image.open(io.BytesIO(image_bytes)) as image:
        ImageOps.exif_transpose(image, in_place=True)
        base = image.convert("RGB")
    if matches:
        from intelligence.logos import replace_logos

        replacements = {}
        if branding:
            files = dict(branding.logo_references())
            for match in matches:
                slot = match["slot"]
                if slot in files:
                    replacements[slot] = _read_logo(files[slot], max(match["box"][2:]))
        if not replace_logos(base, replacements, matches, masks=masks):
            return image_bytes
    else:
        logo = _read_logo(branding.logo, max(1, int(base.width * scale), base.height))
        position = branding.logo_position
        logo = ImageOps.contain(logo, (max(1, int(base.width * scale)), base.height), Image.Resampling.LANCZOS)
        w, h = logo.size
        m = int(base.width * margin)
        horiz = "l" if position in ("tl", "bl") else "r" if position in ("tr", "br") else "c"
        vert = "t" if position in ("tl", "tr") else "b" if position in ("bl", "br") else "c"
        x = {"l": m, "r": base.width - w - m, "c": (base.width - w) // 2}[horiz]
        y = {"t": m, "b": base.height - h - m, "c": (base.height - h) // 2}[vert]
        base.paste(logo, (max(0, min(x, base.width - w)), max(0, min(y, base.height - h))), logo)
    out = io.BytesIO()
    base.save(out, "JPEG", quality=92)
    return out.getvalue()


def prepare_item(ctx, dest_client, media_type: MediaType, file_id: str, image_index: int = 1, stack=None,
                 reader_file=None, *, sticker=False):
    """Bytes (cross-bot, or logo needed) or the file_id itself (same bot, nothing to change)."""
    rule = ctx.rule
    src, dst = rule.source, rule.destination
    branding = getattr(dst, "branding", None)
    account_source = ctx.msg.source_mode == src.SourceMode.TELEGRAM_ACCOUNT
    bale_preview = ctx.msg.source_mode == src.SourceMode.BALE_PUBLIC
    eitaa_preview = ctx.msg.source_mode == src.SourceMode.EITAA_PUBLIC
    rubika = ctx.msg.source_mode == src.SourceMode.RUBIKA_ACCOUNT
    is_photo = media_type == MediaType.PHOTO and not sticker
    action = rule.logo_action
    explicit = is_photo and action in (rule.LogoAction.REMOVE, rule.LogoAction.REPLACE)
    wants_logo = bool(is_photo and action == rule.LogoAction.DEFAULT and branding and branding.apply_logo)
    source_branding = getattr(src, "branding", None)
    references = (list(source_branding.logo_references())
                  if source_branding and is_photo and action != rule.LogoAction.KEEP else [])
    check_file = source_branding and media_type in (
        MediaType.PHOTO, MediaType.ANIMATION, MediaType.VIDEO, MediaType.DOCUMENT
    ) and any(getattr(source_branding, name) for name in (
        source_branding.GIF_FILTERS if media_type in (MediaType.VIDEO, MediaType.ANIMATION)
        else source_branding.PHOTO_FILTERS + source_branding.GIF_FILTERS))
    if sticker and source_branding:
        check_file = check_file or any(getattr(source_branding, name) for name in source_branding.STICKER_FILTERS)
    if explicit and not references:
        raise ValueError("Missing source logo references")
    same_bot = not (account_source or bale_preview or eitaa_preview or rubika) and src.bot_id == dst.bot_id
    if same_bot and not (wants_logo or references or check_file):
        return file_id
    output = reader_file
    if output is None and stack is not None:
        output = stack.enter_context(TemporaryFile())
    options = {"output": output} if output is not None else {}
    try:
        if reader_file is not None:
            data = reader_file
        elif account_source:
            from platforms.telegram.account import download_media

            data = async_to_sync(download_media)(src.external_id, ctx.msg.chat_id, file_id, **options)
        elif rubika:
            from platforms.rubika.account import download_media

            data = download_media(src.external_id, ctx.msg.chat_id, file_id, media_type, **options)
        elif bale_preview:
            from platforms.bale.public_preview import download_media

            data = download_media(file_id, **options)
        elif eitaa_preview:
            from platforms.eitaa.public_preview import download_media

            if media_type == MediaType.VIDEO and not file_id:
                if ctx.msg.album:
                    return None
                raise Skip("eitaa_media_unavailable")
            data = download_media(file_id, **options)
        else:
            src_client = dest_client if same_bot else get_client(src.bot.platform, src.bot.token)
            if output is None:
                data = src_client.download_file(file_id)
            else:
                src_client.download_file_to(file_id, output)
    except Exception:
        if same_bot and not wants_logo and not explicit and not check_file:
            log.exception("Photo unavailable for logo detection")
            return file_id
        raise
    if output is not None:
        output.seek(0)
        if not (wants_logo or references or check_file):
            return output
        data = output.read() if wants_logo or references else output.read(MAX_BYTES + 1)
        output.seek(0)
    if check_file:
        match = matching_filter(ctx, source_branding, data, sticker=sticker)
        if match:
            ctx.logo_matches.append({"image": image_index, **match})
            if match["removed_file"] == "sticker":
                raise Skip("ad_sticker")
            return None
    matches = []
    masks = {}
    if references:
        try:
            from intelligence.logos import find_logos

            matches = find_logos(data, references, masks=masks)
        except Exception:
            if explicit:
                raise
            log.exception("Logo detection failed")
    modified = bool(matches and (explicit or wants_logo)) or bool(wants_logo and branding.logo)
    if modified:
        try:
            destination = None if action == rule.LogoAction.REMOVE else branding
            data = apply_logo(data, destination, matches, masks)
        except Exception:
            if explicit:
                raise
            log.exception("logo overlay failed; sending original image")
    ctx.logo_matches.extend({"image": image_index, **match} for match in matches)
    if same_bot and not modified:
        return file_id
    if output is not None:
        if modified:
            output.seek(0)
            output.write(data)
            output.truncate()
        output.seek(0)
        return output
    return data
