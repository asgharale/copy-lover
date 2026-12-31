import io
import logging

import cv2
import numpy as np
from PIL import Image, ImageOps

log = logging.getLogger(__name__)
PHOTO_LIMIT = 640
MIN_LOGO_SIZE = 18
MATCH_THRESHOLD = 0.88


def _trim_banner(logo):
    """Ignore large white margins around opaque banners exported on a square canvas."""
    if logo.getchannel("A").getextrema() != (255, 255):
        return logo
    bounds = logo.convert("L").point(lambda v: 255 if v < 225 else 0).getbbox()
    if bounds:
        left, top, right, bottom = bounds
        if (top >= logo.height * 0.15 and bottom <= logo.height * 0.85
                and right - left >= 3 * (bottom - top) and right - left >= logo.width * 0.8):
            return logo.crop(bounds)
    return logo


def _match(photo, reference):
    alpha = reference.getchannel("A")
    bounds = alpha.point(lambda value: 255 if value >= 128 else 0).getbbox()
    if not bounds:
        return None
    reference = reference.crop(bounds)
    width, height = reference.size
    photo_height, photo_width = photo.shape
    max_scale = min(photo_width / width, photo_height / height, PHOTO_LIMIT / max(width, height))
    min_scale = MIN_LOGO_SIZE / min(width, height)
    if min_scale > max_scale:
        return None

    # A small scale error can shift the lettering at either end of a long banner.
    step = 1.03 if width >= 3 * height else 1.12
    scale_count = max(1, int(np.ceil(np.log(max_scale / min_scale) / np.log(step))) + 1)
    scales = np.geomspace(min_scale, max_scale, scale_count)
    if min_scale <= 1 <= max_scale:
        scales = [1, *scales]
    best = None
    for scale in scales:
        size = min(photo_width, round(width * scale)), min(photo_height, round(height * scale))
        resized = reference.resize(size, Image.Resampling.LANCZOS)
        template = np.asarray(resized.convert("L"))
        mask = np.asarray(resized.getchannel("A")) >= 128
        pixels = template[mask]
        if pixels.size < MIN_LOGO_SIZE ** 2 // 4:
            continue
        mask_arg = None if mask.all() else mask.astype(np.uint8)
        if pixels.std() < 8:
            if mask.mean() > 0.9:
                continue
            # A flat-color watermark can still be recognized by its silhouette.
            template = mask.astype(np.uint8) * 255
            if pixels.mean() < 128:
                template = 255 - template
            mask_arg = None
        scores = cv2.matchTemplate(photo, template, cv2.TM_CCOEFF_NORMED, mask=mask_arg)
        np.nan_to_num(scores, copy=False, nan=-1, posinf=-1, neginf=-1)
        scores[scores > 1.001] = -1
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score >= MATCH_THRESHOLD and (best is None or score > best["score"]):
            best = {"score": min(1.0, score), "box": (x, y, *size)}
            if score >= 0.98:
                break
    return best


def find_logos(photo_bytes, references):
    """Find uploaded logo artwork in a photo and return boxes in original image pixels."""
    with Image.open(io.BytesIO(photo_bytes)) as image:
        ImageOps.exif_transpose(image, in_place=True)
        original_width, original_height = image.size
        image.thumbnail((PHOTO_LIMIT, PHOTO_LIMIT), Image.Resampling.LANCZOS)
        photo = np.asarray(image.convert("L"))
    height, width = photo.shape
    x_scale, y_scale = original_width / width, original_height / height

    matches = []
    for slot, reference in references:
        try:
            with reference.storage.open(reference.name, "rb") as file, Image.open(file) as image:
                logo = ImageOps.exif_transpose(image).convert("RGBA")
            logo = _trim_banner(logo)
            logo.thumbnail((PHOTO_LIMIT, PHOTO_LIMIT), Image.Resampling.LANCZOS)
            match = _match(photo, logo)
        except (OSError, ValueError, Image.DecompressionBombError, cv2.error):
            log.warning("Unable to read or match source logo slot %s", slot, exc_info=True)
            continue
        if match:
            x, y, width, height = match["box"]
            matches.append({
                "slot": slot,
                "score": round(match["score"], 3),
                "box": [round(x * x_scale), round(y * y_scale),
                        round(width * x_scale), round(height * y_scale)],
            })
    return matches


def _overlaps(box, previous):
    x1, y1, x2, y2 = box
    left, top, right, bottom = previous
    overlap = max(0, min(x2, right) - max(x1, left)) * max(0, min(y2, bottom) - max(y1, top))
    return overlap >= min((x2 - x1) * (y2 - y1), (right - left) * (bottom - top)) / 2


def replace_logos(photo, logo, matches):
    """Reconstruct the background, then optionally place the destination logo."""
    boxes = []
    # A small emblem can score higher than the complete banner containing it.
    def priority(match):
        _, _, width, height = match["box"]
        return width * height, match["score"]

    for match in sorted(matches, key=priority, reverse=True):
        x, y, width, height = match["box"]
        box = (max(0, x), max(0, y), min(photo.width, x + width), min(photo.height, y + height))
        if box[0] < box[2] and box[1] < box[3] and not any(_overlaps(box, other) for other in boxes):
            boxes.append(box)

    replaced = []
    for x1, y1, x2, y2 in boxes:
        width, height = x2 - x1, y2 - y1
        padding = max(4, min(width, height) // 6)
        left, top = max(0, x1 - padding), max(0, y1 - padding)
        right, bottom = min(photo.width, x2 + padding), min(photo.height, y2 + padding)
        region = photo.crop((left, top, right, bottom))
        region.thumbnail((PHOTO_LIMIT, PHOTO_LIMIT), Image.Resampling.LANCZOS)
        sx, sy = region.width / (right - left), region.height / (bottom - top)
        box = (int((x1 - left) * sx), int((y1 - top) * sy),
               int(np.ceil((x2 - left) * sx)), int(np.ceil((y2 - top) * sy)))
        a, b, c, d = box
        mask = np.zeros((region.height, region.width), dtype=np.uint8)
        mask[b:d, a:c] = 255
        if mask.all():
            continue
        filled = Image.fromarray(cv2.inpaint(np.asarray(region), mask, 3, cv2.INPAINT_TELEA))
        patch = filled.crop(box).resize((width, height), Image.Resampling.BICUBIC)
        photo.paste(patch, (x1, y1))
        replaced.append((x1, y1, width, height))

    if logo is None:
        return bool(replaced)
    for x, y, width, height in replaced:
        fitted = ImageOps.contain(logo, (width, height), Image.Resampling.LANCZOS)
        photo.paste(fitted, (x + (width - fitted.width) // 2, y + (height - fitted.height) // 2), fitted)
    return bool(replaced)
