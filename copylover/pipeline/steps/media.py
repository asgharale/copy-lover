import io
import logging

from PIL import Image

from platforms.base import MediaType
from platforms.registry import get_client

log = logging.getLogger(__name__)


def apply_logo(image_bytes: bytes, logo_path: str, position: str,
               scale: float = 0.18, margin: float = 0.025) -> bytes:
    base = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
    logo = Image.open(logo_path).convert("RGBA")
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


def prepare_item(ctx, dest_client, media_type: MediaType, file_id: str):
    """Bytes (cross-bot, or logo needed) or the file_id itself (same bot, nothing to change)."""
    rule = ctx.rule
    src, dst = rule.source, rule.destination
    branding = getattr(dst, "branding", None)
    wants_logo = bool(media_type == MediaType.PHOTO and branding and branding.apply_logo and branding.logo)
    same_bot = src.bot_id == dst.bot_id
    if same_bot and not wants_logo:
        return file_id
    src_client = dest_client if same_bot else get_client(src.bot.platform, src.bot.token)
    data = src_client.download_file(file_id)
    if wants_logo:
        try:
            data = apply_logo(data, branding.logo.path, branding.logo_position)
        except Exception:
            log.exception("logo overlay failed; sending original image")
    return data
