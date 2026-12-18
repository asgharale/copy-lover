import uuid
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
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

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bots")
    platform = models.CharField("پلتفرم", max_length=20, choices=Platform.choices)
    name = models.CharField("نام", max_length=100)
    token = EncryptedTextField("توکن")
    username = models.CharField("نام کاربری", max_length=100, blank=True)
    webhook_secret = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    last_update_id = models.BigIntegerField(default=0)   # polling offset
    is_active = models.BooleanField("فعال", default=True)
    notify_chat_id = models.CharField("چت اعلان‌ها", max_length=50, blank=True)
    link_code = models.CharField(max_length=32, default=generate_link_code, editable=False)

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

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                              related_name="channels", editable=False)   # derived from bot
    bot = models.ForeignKey(Bot, on_delete=models.CASCADE, related_name="channels", verbose_name="ربات")
    title = models.CharField("عنوان", max_length=200)
    external_id = models.CharField("شناسه کانال", max_length=100,
                                   help_text="شناسه عددی یا @username")
    username = models.CharField(max_length=100, blank=True)
    source_mode = models.CharField(
        "روش دریافت پیام", max_length=20, choices=SourceMode.choices, default=SourceMode.BOT,
        help_text="برای حساب تلگرام و بازنشر بله، نام کاربری عمومی کانال را وارد کنید.",
    )

    topic = models.CharField("موضوع کانال", max_length=200, blank=True,
                            help_text="مثلاً «اخبار ورزشی»؛ به تشخیص تبلیغ کمک می‌کند")

    class Meta:
        unique_together = [("bot", "external_id")]
        verbose_name = "کانال"
        verbose_name_plural = "کانال‌ها"

    def __str__(self):
        return f"{self.title} [{self.bot.platform}]"

    def clean(self):
        super().clean()
        self.external_id = normalize_external_id(self.external_id)
        if self.source_mode == self.SourceMode.BOT or not self.bot_id:
            return
        expected = Platform.TELEGRAM if self.source_mode == self.SourceMode.TELEGRAM_ACCOUNT else Platform.BALE
        if self.bot.platform != expected:
            raise ValidationError({"source_mode": "روش دریافت با پیام‌رسان ربات مطابقت ندارد."})
        if not re.fullmatch(r"@[A-Za-z0-9_][A-Za-z0-9_.-]*", self.external_id):
            raise ValidationError({"external_id": "نام کاربری عمومی کانال را وارد کنید."})
        self.external_id = self.external_id.lower()
        if self.pk and self.incoming_rules.exists():
            raise ValidationError({"source_mode": "کانال مقصد باید از روش دریافت مستقیم استفاده کند."})

    def save(self, *args, **kwargs):
        self.external_id = normalize_external_id(self.external_id)
        self.owner_id = self.bot.owner_id
        super().save(*args, **kwargs)


class Branding(TimeStampedModel):
    LOGO_FIELDS = ("logo", "logo_2", "logo_3", "logo_4")

    class LogoPosition(models.TextChoices):
        TL = "tl", "بالا چپ"
        TR = "tr", "بالا راست"
        BL = "bl", "پایین چپ"
        BR = "br", "پایین راست"
        CENTER = "c", "وسط"

    channel = models.OneToOneField(Channel, on_delete=models.CASCADE, related_name="branding")
    signature = models.TextField("امضای کانال", blank=True)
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
