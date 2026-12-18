import io
import logging

import cv2
import numpy as np
from PIL import Image, ImageOps

log = logging.getLogger(__name__)
PHOTO_LIMIT = 640
MIN_LOGO_SIZE = 18
MATCH_THRESHOLD = 0.88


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

    scale_count = max(1, int(np.ceil(np.log(max_scale / min_scale) / np.log(1.12))) + 1)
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
        full = ImageOps.exif_transpose(image).convert("L")
    original_width, original_height = full.size
    full.thumbnail((PHOTO_LIMIT, PHOTO_LIMIT), Image.Resampling.LANCZOS)
    photo = np.asarray(full)
    x_scale, y_scale = original_width / full.width, original_height / full.height

    matches = []
    for slot, reference in references:
        try:
            with reference.storage.open(reference.name, "rb") as file, Image.open(file) as image:
                logo = ImageOps.exif_transpose(image).convert("RGBA")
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
