"""Compare whole attachments, independently of watermark detection."""
import io
import logging
import tempfile
from pathlib import Path

from django.core.exceptions import ValidationError
from PIL import Image, ImageChops, ImageOps, ImageStat

log = logging.getLogger(__name__)
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 12_000_000
MAX_FRAMES = 240
MAX_SECONDS = 20
SAMPLES = 9


def _thumbnail(image):
    if image.has_transparency_data:
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, "white")
        image.paste(rgba, mask=rgba.getchannel("A"))
    return image.convert("RGB").resize((64, 64), Image.Resampling.LANCZOS)


def _image(stream):
    with Image.open(stream, formats=("GIF", "JPEG", "PNG", "WEBP")) as img:
        if img.width * img.height > MAX_PIXELS:
            raise ValueError
        if img.format != "GIF":
            if getattr(img, "is_animated", False):
                raise ValueError
            frame = ImageOps.exif_transpose(img)
            return frame.width / frame.height, 0, [_thumbnail(frame)]
        frames, ends, duration = [], [], 0
        for i in range(MAX_FRAMES + 1):
            try:
                img.seek(i)
            except EOFError:
                break
            if i == MAX_FRAMES or (i + 1) * img.width * img.height > 100_000_000:
                raise ValueError
            duration += (img.info.get("duration") or 100) / 1000
            if duration > MAX_SECONDS + .001:
                raise ValueError
            frames.append(_thumbnail(img))
            ends.append(duration)
        if len(frames) < 2:
            raise ValueError
        samples = [frames[next(i for i, end in enumerate(ends) if end > duration * j / SAMPLES)]
                   for j in range(SAMPLES)]
        samples.append(frames[-1])
        return img.width / img.height, duration, samples


def validate_reference(upload, animated):
    try:
        if upload.size > MAX_BYTES:
            raise ValueError
        upload.seek(0)
        _, duration, _ = _image(upload)
        if bool(duration) != animated:
            raise ValueError
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        message = ("گیف متحرک معتبر تا ۲۰ ثانیه و ۲۴۰ فریم انتخاب کنید." if animated else
                   "یک عکس ثابت با فرمت جی‌پی‌جی، پی‌ان‌جی یا وب‌پی انتخاب کنید.")
        raise ValidationError(message + " حجم یا ابعاد فایل را هم بررسی کنید.") from exc
    finally:
        upload.seek(0)


def _video(data):
    # Messengers often transcode a GIF to a silent MP4. Never match just a poster frame.
    import cv2
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "clip.mp4"
        path.write_bytes(data)
        cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])
        try:
            count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            fps = cap.get(cv2.CAP_PROP_FPS)
            pixels = cap.get(cv2.CAP_PROP_FRAME_WIDTH) * cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
            if not (2 <= count <= 600 and fps > 0 and count / fps <= MAX_SECONDS + .25
                    and 0 < pixels <= 4_000_000 and count * pixels <= 150_000_000):
                return None
            indices = [count * j // SAMPLES for j in range(SAMPLES)] + [count - 1]
            frames = {}
            for i in range(count):
                if not cap.grab():
                    return None
                if i in indices:
                    ok, frame = cap.retrieve()
                    if not ok:
                        return None
                    height, width = frame.shape[:2]
                    frames[i] = _thumbnail(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
            return width / height, count / fps, [frames[i] for i in indices]
        finally:
            cap.release()


def _similar(left, right):
    ratio, duration, frames = left
    other_ratio, other_duration, others = right
    if abs(ratio / other_ratio - 1) > .035 or len(frames) != len(others):
        return False
    if abs(duration - other_duration) > max(.15, duration * .10):
        return False
    for frame, other in zip(frames, others):
        diff = ImageChops.difference(frame, other)
        if max(ImageStat.Stat(diff).rms) > 12:
            return False
        # A small area of different text on a common background is significant.
        if max(high for _, high in diff.resize((8, 8), Image.Resampling.BOX).getextrema()) > 26:
            return False
    return True


def matching_filter(ctx, branding, data, *, sticker=False):
    if len(data) > MAX_BYTES:
        return None
    video = data[4:8] == b"ftyp"
    animated = video or data.startswith((b"GIF87a", b"GIF89a"))
    fields = branding.GIF_FILTERS if animated else branding.PHOTO_FILTERS
    if sticker:
        fields = branding.STICKER_FILTERS + fields
    if not any(getattr(branding, name) for name in fields):
        return None
    try:
        if video:
            try:
                import cv2
            except (ImportError, RuntimeError):
                log.exception("MP4 logo comparison unavailable, preserving the video")
                return None
            try:
                incoming = _video(data)
            except cv2.error:
                return None
        else:
            incoming = _image(io.BytesIO(data))
    except (OSError, ValueError, OverflowError, SyntaxError, EOFError, Image.DecompressionBombError):
        return None
    if incoming is None:
        return None
    for name in fields:
        reference = getattr(branding, name)
        if not reference:
            continue
        if name not in ctx.caption_references:
            try:
                with reference.storage.open(reference.name, "rb") as stream:
                    ctx.caption_references[name] = _image(stream)
            except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
                log.warning("Unreadable caption reference %s", name)
                continue
        if _similar(incoming, ctx.caption_references[name]):
            kind = "sticker" if name in branding.STICKER_FILTERS else "gif" if animated else "photo"
            return {"slot": int(name[-1]), "removed_file": kind}
    return None
