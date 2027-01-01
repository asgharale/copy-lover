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
    # A translucent watermark may have no fully opaque pixels.
    threshold = max(1, (alpha.getextrema()[1] + 1) // 2)
    bounds = alpha.point(lambda value: 255 if value >= threshold else 0).getbbox()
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
    step = 1.03 if width >= 2.5 * height else 1.12
    scale_count = max(1, int(np.ceil(np.log(max_scale / min_scale) / np.log(step))) + 1)
    scales = np.geomspace(min_scale, max_scale, scale_count)
    if min_scale <= 1 <= max_scale:
        scales = [1, *scales]
    gray = np.asarray(reference.convert("L"))
    opacity = np.asarray(reference.getchannel("A"))
    opaque = opacity.min() >= threshold
    best = None

    def search(size, region, left=0, top=0):
        nonlocal best
        if size[0] > region.shape[1] or size[1] > region.shape[0]:
            return
        template = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
        mask = None if opaque else cv2.resize(opacity, size, interpolation=cv2.INTER_AREA) >= threshold
        pixels = template if opaque else template[mask]
        if pixels.size < MIN_LOGO_SIZE ** 2 // 4:
            return
        mask_arg = None if opaque else mask.astype(np.uint8)
        if pixels.std() < 8:
            if opaque or mask.mean() > 0.9:
                return
            # A flat-color watermark can still be recognized by its silhouette.
            template = mask.astype(np.uint8) * 255
            if pixels.mean() < 128:
                template = 255 - template
            mask_arg = None
        scores = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED, mask=mask_arg)
        np.nan_to_num(scores, copy=False, nan=-1, posinf=-1, neginf=-1)
        scores[scores > 1.001] = -1
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score >= 0.55 and (best is None or score > best["score"]):
            best = {"score": min(1.0, score), "box": (x + left, y + top, *size), "mask": mask}

    for scale in scales:
        search((round(width * scale), round(height * scale)), photo)
        if best and best["score"] >= 0.99:
            return best

    # Refine only around the strongest candidate. A few pixels of scale error
    # can both hide a valid match and leave a dark edge after inpainting.
    if best:
        x, y, w, h = best["box"]
        span = max(w, h)
        radius = max(2, round(span * (step - 1) * 0.7))
        left, top = max(0, x - radius), max(0, y - radius)
        region = photo[top:y + h + radius, left:x + w + radius]
        for side in range(span - radius, span + radius + 1):
            scale = side / max(width, height)
            if min_scale <= scale <= max_scale:
                search((round(width * scale), round(height * scale)), region, left, top)
    return best if best and best["score"] >= MATCH_THRESHOLD else None


def find_logos(photo_bytes, references, *, masks=None):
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
                image.thumbnail((PHOTO_LIMIT, PHOTO_LIMIT), Image.Resampling.LANCZOS)
                ImageOps.exif_transpose(image, in_place=True)
                logo = image.convert("RGBA")
            logo = _trim_banner(logo)
            match = _match(photo, logo)
        except (OSError, ValueError, Image.DecompressionBombError, cv2.error):
            log.warning("Unable to read or match source logo slot %s", slot, exc_info=True)
            continue
        if match:
            x, y, width, height = match["box"]
            if masks is not None and match["mask"] is not None:
                masks[slot] = match["mask"].astype(np.uint8) * 255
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


def replace_logos(photo, replacements, matches, *, masks=None):
    """Repair each region once, then overlay only its numbered replacement."""
    boxes = []
    # A small emblem can score higher than the complete banner containing it.
    def priority(match):
        _, _, width, height = match["box"]
        return width * height, match["score"]

    for match in sorted(matches, key=priority, reverse=True):
        x, y, width, height = match["box"]
        box = (max(0, x), max(0, y), min(photo.width, x + width), min(photo.height, y + height))
        if box[0] >= box[2] or box[1] >= box[3]:
            continue
        if any(_overlaps(box, other) for other, _ in boxes):
            match["action"] = "overlap"
            continue
        boxes.append((box, match))

    replaced = []
    for (x1, y1, x2, y2), match in boxes:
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
        shape = (masks or {}).get(match["slot"])
        if shape is None:
            mask[b:d, a:c] = 255
        else:
            mask[b:d, a:c] = cv2.resize(shape, (c - a, d - b), interpolation=cv2.INTER_NEAREST)
        # Cover antialiasing and JPEG edges without wiping transparent corners.
        mask = cv2.dilate(mask, np.ones((5, 5), np.uint8))
        if mask.all():
            continue
        pixels = np.asarray(region)
        surroundings = pixels[mask == 0]
        if surroundings.std(axis=0).max() < 4:
            # JPEG ringing around a banner can tint an otherwise flat background.
            color = tuple(int(v) for v in np.median(surroundings, axis=0))
            filled = Image.new("RGB", region.size, color)
        else:
            filled = Image.fromarray(cv2.inpaint(pixels, mask, 3, cv2.INPAINT_NS))
        size = (right - left, bottom - top)
        photo.paste(filled.resize(size, Image.Resampling.BICUBIC), (left, top),
                    Image.fromarray(mask).resize(size, Image.Resampling.BILINEAR))
        replaced.append((match, x1, y1, width, height))

    for match, x, y, width, height in replaced:
        logo = replacements.get(match["slot"])
        if logo is None:
            match["action"] = "removed"
            continue
        fitted = ImageOps.contain(logo, (width, height), Image.Resampling.LANCZOS)
        photo.paste(fitted, (x + (width - fitted.width) // 2, y + (height - fitted.height) // 2), fitted)
        match["action"] = "replaced"
    return bool(replaced)
