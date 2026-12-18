import logging

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import ChatIdentity, User
from core.phone import normalize_phone

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5


def user_for(platform: str, uid: str):
    ident = (ChatIdentity.objects.select_related("user")
             .filter(platform=platform, chat_id=uid, verified_at__isnull=False,
                     user__is_active=True, user__is_staff=True).first())
    return ident.user if ident else None


def verify_contact(platform: str, sender: dict, chat_id: str, contact: dict):
    """-> (user | None, message). The shared contact must be the sender's OWN, and its phone must belong to an account."""
    uid = str(sender.get("id", ""))
    if not uid.isascii() or not uid.isdecimal() or uid != str(chat_id):
        return None, "ورود فقط در گفتگوی خصوصی خودتان ممکن است."
    key = f"ctl:attempts:{platform}:{uid}"
    cache.add(key, 0, 3600)
    if cache.incr(key) > MAX_ATTEMPTS:
        return None, "تعداد تلاش‌ها زیاد است؛ یک ساعت بعد دوباره تلاش کنید."

    contact_uid = contact.get("user_id")
    if contact_uid is None and settings.CONTROL_REQUIRE_CONTACT_USER_ID:
        return None, "نمی‌توان تأیید کرد این شماره متعلق به خود شماست."
    if contact_uid is not None and str(contact_uid) != uid:
        return None, "فقط شماره‌ی خودتان را با دکمه‌ی «ارسال شماره من» بفرستید."

    phone = normalize_phone(contact.get("phone_number"))
    try:
        with transaction.atomic():
            user = (User.objects.select_for_update().filter(phone=phone, is_active=True, is_staff=True).first()
                    if phone else None)
            if user is None:
                log.info("control login: unknown phone on %s from %s", platform, uid)
                return None, "این شماره برای حساب مدیریت ثبت نشده است."

            ident, _ = ChatIdentity.objects.select_for_update().get_or_create(user=user, platform=platform)
            username = (sender.get("username") or "").lower()
            if ident.chat_id and ident.chat_id != uid:
                return None, "این حساب برای کاربر دیگری در همین پیام‌رسان ثبت شده است."
            if ident.username and ident.username != username:
                return None, "نام کاربری شما با نام کاربری ثبت‌شده برای حساب مطابقت ندارد."

            ChatIdentity.objects.filter(pk=ident.pk).update(chat_id=uid, verified_at=timezone.now())
    except IntegrityError:
        return None, "این شناسه پیام‌رسان به حساب دیگری متصل است."
    cache.delete(key)
    return user, "ok"
