import re
from urllib.parse import urlsplit

import httpx
from django.core.exceptions import ValidationError

from platforms.base import PlatformError
from platforms.bale.public_preview import read_preview as read_bale
from platforms.eitaa.public_preview import read_preview as read_eitaa
from .models import normalize_external_id


PREVIEWS = {"eitaa_public": ("ایتا", "eitaa.com"), "bale_public": ("بله", "ble.ir")}
RUBIKA_WARNING = "این کانال روبیکاست. پایش خودکار روبیکا فعلاً پشتیبانی نمی‌شود. برای ایتا، پیوند عمومی کانال ایتا را وارد کنید."


def preview_error(mode, error):
    name = PREVIEWS[mode][0]
    if error.code in (400, 403, 404):
        return f"کانال عمومی در {name} قابل خواندن نیست. شناسه و پیام‌رسان را بررسی کنید. کانال روبیکا با ربات {name} قابل دریافت نیست."
    return f"بررسی کانال در {name} فعلاً ممکن نیست. چند دقیقه دیگر دوباره تلاش کنید."


def validate_preview(mode, value):
    if mode not in PREVIEWS:
        return
    name, host = PREVIEWS[mode]
    if "/" in value:
        try:
            url = urlsplit(value if "://" in value else "https://" + value)
        except ValueError:
            raise ValidationError("پیوند کانال معتبر نیست.") from None
        domain = url.netloc.lower().removeprefix("www.")
        if domain in ("rubika.ir", "web.rubika.ir"):
            raise ValidationError(RUBIKA_WARNING)
        if url.scheme not in ("http", "https") or domain != host:
            raise ValidationError(f"پیوند کانال {name} را از {host} وارد کنید.")
        value = url.path.strip("/")
        if host == "ble.ir":
            value = value.removeprefix("s/")
        if "/" in value:
            raise ValidationError("پیوند خود کانال را وارد کنید، نه پیوند یک پیام.")
    handle = normalize_external_id(value).lower()
    if not re.fullmatch(r"@[a-z0-9_]{1,99}", handle):
        raise ValidationError("نام کاربری عمومی کانال را مانند @example وارد کنید.")
    reader = read_eitaa if mode == "eitaa_public" else read_bale
    try:
        with httpx.Client(timeout=4, trust_env=False) as client:
            reader(client, handle)
    except PlatformError as exc:
        raise ValidationError(preview_error(mode, exc)) from None
    return handle
