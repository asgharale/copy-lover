from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from core.models import TimeStampedModel


class CopyRule(TimeStampedModel):
    OWNER_LOOKUP = "owner"

    class Mode(models.TextChoices):
        TEXT_ONLY = "text", "فقط متن"
        CLEAN_TEXT = "clean_text", "متن و کپشن، بدون لینک و رسانه"
        MEDIA_WITH_TEXT = "media", "فقط پیام‌های دارای عکس/فایل (با متن)"
        ALL = "all", "همه"

    class LogoAction(models.TextChoices):
        DEFAULT = "default", "طبق تنظیمات کانال مقصد"
        KEEP = "keep", "بدون تغییر"
        REMOVE = "remove", "حذف لوگوهای شناسایی‌شده"
        REPLACE = "replace", "جایگزینی لوگوهای شناسایی‌شده با لوگوی مقصد"

    class DedupPolicy(models.TextChoices):
        OFF = "off", "غیرفعال"
        ASK = "ask", "پرسیدن از مدیر"
        SKIP = "skip", "رد خودکار"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                              related_name="rules", editable=False)
    source = models.ForeignKey("bots.Channel", on_delete=models.CASCADE,
                               related_name="outgoing_rules", verbose_name="کانال مبدأ")
    destination = models.ForeignKey("bots.Channel", on_delete=models.CASCADE,
                                    related_name="incoming_rules", verbose_name="کانال مقصد")
    mode = models.CharField("نوع پیام", max_length=10, choices=Mode.choices, default=Mode.ALL)
    prefix = models.TextField("متن ابتدای پیام", blank=True, max_length=2000)
    suffix = models.TextField("متن انتهای پیام", blank=True, max_length=2000,
                              help_text="اگر خالی باشد، امضای کانال مقصد استفاده می‌شود.")
    replacements = models.TextField("تغییر کلمات و شکلک‌ها", blank=True, max_length=4000,
        help_text="هر خط یک تغییر مانند «خبر => گزارش» یا «🔴 => 🟢». برای حذف فقط عبارت را بنویسید. این تغییرات بر تنظیمات مبدأ اولویت دارند.")
    logo_action = models.CharField("لوگوی عکس", max_length=10, choices=LogoAction.choices,
        default=LogoAction.DEFAULT, help_text="تا چهار لوگوی مرجع در کانال مبدأ و لوگوی جایگزین در مقصد تنظیم کنید.")
    skip_ads = models.BooleanField("حذف تبلیغات", default=True)
    replace_signature = models.BooleanField("جایگزینی امضا", default=True)
    sync_edits = models.BooleanField("همگام‌سازی ویرایش", default=True)

    dedup_policy = models.CharField("خبر تکراری", max_length=5, choices=DedupPolicy.choices,
                                    default=DedupPolicy.ASK,
                                    help_text="«پرسیدن» به حساب تأییدشده در ربات بله یا تلگرام اعلان می‌فرستد؛ پیام در پنل هم قابل بررسی است.")
    dedup_window_days = models.PositiveSmallIntegerField("بازه بررسی (روز)", default=7)
    dedup_threshold = models.FloatField("آستانه شباهت", default=0.80,
                                        validators=[MinValueValidator(0.5), MaxValueValidator(1.0)])

    use_llm = models.BooleanField(
        "استفاده از هوش مصنوعی", default=True,
        help_text="در موارد مبهم، متن پیام برای مدل زبانی خارجی ارسال می‌شود. برای محتوای خصوصی غیرفعال کنید.")
    is_active = models.BooleanField("فعال", default=True)

    class Meta:
        unique_together = [("source", "destination")]
        verbose_name = "قانون کپی"
        verbose_name_plural = "قوانین کپی"

    def __str__(self):
        return f"{self.source} ← {self.destination}"

    def replacement_pairs(self):
        for line in self.replacements.splitlines():
            if line.strip():
                phrase, _, replacement = line.partition("=>")
                yield phrase.strip().lower(), replacement.strip()

    def clean(self):
        seen = set()
        for phrase, _ in self.replacement_pairs():
            if not phrase or phrase in seen:
                raise ValidationError({"replacements": "عبارت مبدأ خالی یا تکراری است."})
            seen.add(phrase)
        if not (self.source_id and self.destination_id):
            return
        if self.logo_action in (self.LogoAction.REMOVE, self.LogoAction.REPLACE):
            source_brand = getattr(self.source, "branding", None)
            if not source_brand or not any(source_brand.logo_references()):
                raise ValidationError({"logo_action": "ابتدا لوگوی مرجع را در کانال مبدأ ثبت کنید."})
        from platforms.registry import get_client_class
        if self.source_id == self.destination_id:
            raise ValidationError("مبدأ و مقصد نمی‌توانند یکی باشند.")
        if self.source.owner_id != self.destination.owner_id:
            raise ValidationError("هر دو کانال باید متعلق به یک کاربر باشند.")
        if self.destination.source_mode != self.destination.SourceMode.BOT:
            raise ValidationError("کانال دریافت عمومی فقط می‌تواند مبدأ باشد.")
        if (self.source.source_mode == self.source.SourceMode.BOT
                and not get_client_class(self.source.bot.platform).can_receive):
            raise ValidationError("این پلتفرم امکان دریافت پیام ندارد و فقط می‌تواند مقصد باشد.")
        if not get_client_class(self.destination.bot.platform).can_send:
            raise ValidationError("این پلتفرم امکان ارسال پیام ندارد.")
        if CopyRule.objects.filter(source=self.destination, destination=self.source).exists():
            raise ValidationError("قانون معکوس وجود دارد و باعث حلقه می‌شود.")

    def save(self, *args, **kwargs):
        self.owner_id = self.source.owner_id
        super().save(*args, **kwargs)


class SignaturePattern(TimeStampedModel):
    """Manual patterns removed from a source channel's messages."""
    source = models.ForeignKey("bots.Channel", on_delete=models.CASCADE,
                               related_name="signature_patterns", verbose_name="کانال مبدأ")
    pattern = models.TextField("عبارت")
    is_regex = models.BooleanField("عبارت منظم", default=False)
    is_active = models.BooleanField("فعال", default=True)

    class Meta:
        verbose_name = "الگوی امضا (دستی)"
        verbose_name_plural = "الگوهای امضا (دستی)"

    def __str__(self):
        return self.pattern[:50]


class AdKeyword(TimeStampedModel):
    """owner=None -> global. channel=None -> all channels of that owner."""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, verbose_name="مالک", on_delete=models.CASCADE)
    channel = models.ForeignKey("bots.Channel", null=True, blank=True, on_delete=models.CASCADE,
                                verbose_name="کانال مبدأ")
    keyword = models.CharField("کلمه کلیدی تبلیغ", max_length=200)

    class Meta:
        verbose_name = "کلمه تبلیغاتی"
        verbose_name_plural = "کلمات تبلیغاتی"

    def __str__(self):
        return self.keyword


class AdApproval(TimeStampedModel):
    def __str__(self):
        return f"استثنای تبلیغ شمارهٔ {self.pk}"

    rule = models.ForeignKey(CopyRule, on_delete=models.CASCADE, related_name="ad_approvals",
                             verbose_name="قانون کپی")
    fingerprint = models.CharField(max_length=64, editable=False)
    sample = models.CharField("نمونه متن", max_length=400)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("rule", "fingerprint"), name="unique_ad_approval")]
        verbose_name = "استثنای تبلیغ"
        verbose_name_plural = "استثناهای تبلیغ"


class MessageLog(TimeStampedModel):
    OWNER_LOOKUP = "rule__owner"

    def __str__(self):
        return f"گزارش پیام شمارهٔ {self.pk}"

    class Status(models.TextChoices):
        PENDING = "pending", "در حال پردازش"
        AWAITING = "awaiting", "در انتظار تأیید"
        COPIED = "copied", "کپی شد"
        SKIPPED = "skipped", "رد شد"
        FAILED = "failed", "ناموفق"

    rule = models.ForeignKey(CopyRule, verbose_name="قانون کپی", on_delete=models.CASCADE, related_name="logs")
    source_message_id = models.CharField("شناسه پیام مبدأ", max_length=50)
    source_mode = models.CharField("روش دریافت", max_length=20, default="bot", editable=False)
    dest_message_id = models.CharField("شناسه پیام مقصد", max_length=50, blank=True)
    status = models.CharField("وضعیت", max_length=10, choices=Status.choices)
    skip_reason = models.CharField("دلیل رد", max_length=100, blank=True)
    error = models.TextField("خطا", blank=True)
    has_media = models.BooleanField("دارای رسانه", default=False)
    is_split = models.BooleanField("ارسال در چند بخش", default=False)
    removed_lines = models.JSONField("خطوط حذف‌شده", default=list, blank=True)
    logo_matches = models.JSONField("لوگوهای شناسایی‌شده", default=list, blank=True)
    preview = models.CharField("پیش‌نمایش", max_length=400, blank=True)
    review_data = models.JSONField("داده‌های بازبینی", null=True, editable=False)

    def logo_report(self):
        lines = []
        for match in self.logo_matches or []:
            image, slot = match["image"], match["slot"]
            if match.get("removed_file"):
                kind = {"gif": "گیف", "sticker": "استیکر"}.get(match["removed_file"], "عکس")
                lines.append(f"حذف فایل {image} به دلیل تطابق با {kind} نمونهٔ {slot}")
                continue
            action = {"removed": "پاک شد", "replaced": f"با لوگوی {slot} مقصد جایگزین شد",
                      "overlap": "با نمونهٔ دیگر هم‌پوشانی داشت و جداگانه تغییر نکرد"}
            result = action.get(match.get("action"), "شناسایی شد")
            lines.append(f"عکس {image}، لوگوی {slot} مبدأ {result} (شباهت {match['score']:.0%})")
        return "\n".join(lines)

    class Meta:
        unique_together = [("rule", "source_message_id")]
        verbose_name = "گزارش پیام"
        verbose_name_plural = "گزارش پیام‌ها"
