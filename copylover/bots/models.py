import uuid
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone
from core.fields import EncryptedTextField
from core.models import TimeStampedModel
import re
import secrets


class Platform(models.TextChoices):
    BALE = "bale", "بله"
    EITAA = "eitaa", "ایتا"
    TELEGRAM = "telegram", "تلگرام"


def normalize_external_id(value: str) -> str:
    v = (value or "").strip()
    if "/" in v:                                  # pasted link -> last part
        v = v.rstrip("/").rsplit("/", 1)[-1]
    if v and not v.startswith("@") and not v.lstrip("-").isdigit():
        v = "@" + v
    return v

def generate_link_code() -> str:
    return secrets.token_urlsafe(9)

class Bot(TimeStampedModel):
    OWNER_LOOKUP = "owner"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="مالک", on_delete=models.CASCADE, related_name="bots")
    platform = models.CharField("پلتفرم", max_length=20, choices=Platform.choices)
    name = models.CharField("نام", max_length=100)
    token = EncryptedTextField("توکن")
    username = models.CharField("نام کاربری", max_length=100, blank=True)
    webhook_secret = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    last_update_id = models.BigIntegerField(default=0)   # polling offset
    is_active = models.BooleanField("فعال", default=True)
    notify_chat_id = models.CharField("چت اعلان‌ها", max_length=50, blank=True)
    link_code = models.CharField("کد اتصال", max_length=32, default=generate_link_code, editable=False)

    class Meta:
        verbose_name = "ربات"
        verbose_name_plural = "ربات‌ها"

    def __str__(self):
        return f"{self.name} ({self.get_platform_display()})"

    @property
    def webhook_url(self) -> str:
        base = settings.PUBLIC_BASE_URL.rstrip("/")
        return base + reverse("webhooks:receive", args=[self.platform, self.webhook_secret])


class Channel(TimeStampedModel):
    """A channel associated with a copy bot."""
    OWNER_LOOKUP = "owner"

    class SourceMode(models.TextChoices):
        BOT = "bot", "دریافت مستقیم توسط ربات"
        TELEGRAM_ACCOUNT = "telegram_account", "خواندن با حساب تلگرام"
        BALE_FORWARD = "bale_forward", "ارسال پیام بازنشرشده به ربات بله"
        BALE_PUBLIC = "bale_public", "پیش‌نمایش عمومی بله"
        EITAA_PUBLIC = "eitaa_public", "پیش‌نمایش عمومی ایتا"
        RUBIKA_ACCOUNT = "rubika_account", "خواندن کانال عمومی روبیکا با حساب کاربری"

    AUTOMATIC_SOURCES = (SourceMode.TELEGRAM_ACCOUNT, SourceMode.BALE_PUBLIC, SourceMode.EITAA_PUBLIC,
                         SourceMode.RUBIKA_ACCOUNT)
    SOURCE_PLATFORMS = {
        SourceMode.TELEGRAM_ACCOUNT: Platform.TELEGRAM,
        SourceMode.BALE_FORWARD: Platform.BALE,
        SourceMode.BALE_PUBLIC: Platform.BALE,
        SourceMode.EITAA_PUBLIC: Platform.EITAA,
        SourceMode.RUBIKA_ACCOUNT: Platform.EITAA,  # publishing bot
    }

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="مالک", on_delete=models.CASCADE,
                              related_name="channels", editable=False)   # derived from bot
    bot = models.ForeignKey(Bot, on_delete=models.CASCADE, related_name="channels", verbose_name="ربات")
    title = models.CharField("عنوان", max_length=200)
    external_id = models.CharField("شناسه کانال", max_length=100,
                                   help_text="شناسه عددی یا @username")
    username = models.CharField("نام کاربری", max_length=100, blank=True)
    source_mode = models.CharField(
        "روش دریافت پیام", max_length=20, choices=SourceMode.choices, default=SourceMode.BOT,
        help_text="برای روش‌های دریافت عمومی، نام کاربری عمومی کانال را وارد کنید.",
    )
    watch_started_at = models.DateTimeField("شروع پایش عمومی", null=True, blank=True, editable=False)
    watch_warning = models.CharField("هشدار پایش", max_length=250, blank=True, editable=False)
    delivery_enabled = models.BooleanField(
        "ارسال به این مقصد فعال است", default=True,
        help_text="با خاموش کردن، مبدأها پایش می‌شوند اما پیام تازه‌ای به این مقصد فرستاده نمی‌شود.",
    )
    quiet_start = models.TimeField(
        "شروع سکوت شبانه", null=True, blank=True,
        help_text="از این ساعت تا پایان سکوت ارسال متوقف می‌شود. ساعت تهران است.",
    )
    quiet_end = models.TimeField(
        "پایان سکوت شبانه", null=True, blank=True,
        help_text="ساعت بیدار شدن مقصد. برای سکوت شبانه، این ساعت معمولاً صبح است.",
    )

    topic = models.CharField("موضوع کانال", max_length=200, blank=True,
                            help_text="مثلاً «اخبار ورزشی»؛ به تشخیص تبلیغ کمک می‌کند")

    class Meta:
        unique_together = [("bot", "external_id")]
        verbose_name = "کانال"
        verbose_name_plural = "کانال‌ها"

    def __str__(self):
        platform = "روبیکا" if self.source_mode == self.SourceMode.RUBIKA_ACCOUNT else self.bot.get_platform_display()
        return f"{self.title} ({platform})"

    def destination_is_open(self, at=None):
        if not self.delivery_enabled:
            return False
        if self.quiet_start is None or self.quiet_end is None or self.quiet_start == self.quiet_end:
            return True
        current = timezone.localtime(at or timezone.now()).time()
        if self.quiet_start < self.quiet_end:
            return not (self.quiet_start <= current < self.quiet_end)
        return not (current >= self.quiet_start or current < self.quiet_end)

    def clean(self):
        super().clean()
        if (self.quiet_start is None) != (self.quiet_end is None):
            raise ValidationError({"quiet_end": "شروع و پایان سکوت شبانه را هر دو وارد کنید یا هر دو خالی بگذارید."})
        self.external_id = normalize_external_id(self.external_id)
        if self.source_mode == self.SourceMode.BOT or not self.bot_id:
            return
        if self.bot.platform != self.SOURCE_PLATFORMS.get(self.source_mode):
            raise ValidationError({"source_mode": "روش دریافت با پیام‌رسان ربات مطابقت ندارد."})
        pattern = r"@[A-Za-z0-9_]+" if self.source_mode in self.AUTOMATIC_SOURCES else r"@[A-Za-z0-9_][A-Za-z0-9_.-]*"
        if not re.fullmatch(pattern, self.external_id):
            raise ValidationError({"external_id": "نام کاربری عمومی کانال را وارد کنید."})
        self.external_id = self.external_id.lower()
        if self.pk and self.incoming_rules.exists():
            raise ValidationError({"source_mode": "کانال مقصد باید از روش دریافت مستقیم استفاده کند."})

    def save(self, *args, **kwargs):
        self.external_id = normalize_external_id(self.external_id)
        self.owner_id = self.bot.owner_id
        if self.pk and self.watch_started_at:
            updated = kwargs.get("update_fields")
            fields = ("source_mode", "external_id", "bot_id")
            if updated is not None:
                fields = tuple(field for field in fields if field in updated or field.removesuffix("_id") in updated)
            previous = type(self).objects.filter(pk=self.pk).values(*fields).first() if fields else None
            if previous and any(value != getattr(self, field) for field, value in previous.items()):
                self.watch_started_at = None
                if updated is not None:
                    kwargs["update_fields"] = {*updated, "watch_started_at"}
        super().save(*args, **kwargs)

    def set_watching(self, start):
        if self.source_mode not in self.AUTOMATIC_SOURCES:
            return False
        return bool(type(self).objects.filter(
            pk=self.pk, source_mode=self.source_mode, external_id=self.external_id, watch_started_at__isnull=start,
        ).update(watch_started_at=timezone.now() if start else None, watch_warning=""))


class Branding(TimeStampedModel):
    LOGO_FIELDS = ("logo", "logo_2", "logo_3", "logo_4")
    PHOTO_FILTERS = ("caption_photo_1", "caption_photo_2")
    GIF_FILTERS = ("caption_gif_1", "caption_gif_2")
    STICKER_FILTERS = ("ad_sticker_1", "ad_sticker_2", "ad_sticker_3")

    class LogoPosition(models.TextChoices):
        TL = "tl", "بالا چپ"
        TR = "tr", "بالا راست"
        BL = "bl", "پایین چپ"
        BR = "br", "پایین راست"
        CENTER = "c", "وسط"

    channel = models.OneToOneField(Channel, on_delete=models.CASCADE, related_name="branding")
    signature = models.TextField("امضای کانال", blank=True)
    caption_photo_1 = models.ImageField("عکس نمونهٔ ۱", upload_to="caption_refs/", blank=True)
    caption_photo_2 = models.ImageField("عکس نمونهٔ ۲", upload_to="caption_refs/", blank=True)
    caption_gif_1 = models.ImageField("گیف نمونهٔ ۱", upload_to="caption_refs/", blank=True)
    caption_gif_2 = models.ImageField("گیف نمونهٔ ۲", upload_to="caption_refs/", blank=True)
    ad_sticker_1 = models.ImageField("استیکر تبلیغاتی ۱", upload_to="caption_refs/", blank=True, null=True)
    ad_sticker_2 = models.ImageField("استیکر تبلیغاتی ۲", upload_to="caption_refs/", blank=True, null=True)
    ad_sticker_3 = models.ImageField("استیکر تبلیغاتی ۳", upload_to="caption_refs/", blank=True, null=True)
    logo = models.ImageField("لوگو", upload_to="logos/", blank=True)
    logo_2 = models.ImageField("لوگوی مرجع ۲", upload_to="logos/", blank=True)
    logo_3 = models.ImageField("لوگوی مرجع ۳", upload_to="logos/", blank=True)
    logo_4 = models.ImageField("لوگوی مرجع ۴", upload_to="logos/", blank=True)
    logo_position = models.CharField("محل لوگو", max_length=2, choices=LogoPosition.choices,
                                     default=LogoPosition.BR)
    apply_logo = models.BooleanField("درج لوگو روی تصاویر", default=False)

    class Meta:
        verbose_name = "برندینگ"
        verbose_name_plural = "برندینگ"

    def logo_references(self):
        for slot, field in enumerate(self.LOGO_FIELDS, start=1):
            logo = getattr(self, field)
            if logo:
                yield slot, logo
