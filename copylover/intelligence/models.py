from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.utils import timezone
from pgvector.django import VectorField

from core.models import TimeStampedModel


class ChannelProfile(models.Model):
    channel = models.OneToOneField("bots.Channel", on_delete=models.CASCADE, related_name="profile")
    messages_seen = models.PositiveIntegerField(default=0)


class ChannelKeyword(TimeStampedModel):
    class Kind(models.TextChoices):
        PHRASE = "phrase", "عبارت یا لینک مشخص"
        LINKS = "links", "همهٔ لینک‌ها و شناسه‌ها"
        HINT = "hint", "راهنمای تشخیص امضا"

    kind = models.CharField("کاربرد", max_length=10, choices=Kind.choices, default=Kind.PHRASE)
    channel = models.ForeignKey("bots.Channel", on_delete=models.CASCADE, related_name="keywords",
                                verbose_name="کانال مبدأ")
    MAX_PER_CHANNEL = 10
    keyword = models.CharField("عبارت یا لینک", max_length=200, blank=True,
                               help_text="برای همهٔ لینک‌ها خالی بگذارید.")
    replacement = models.CharField("عبارت جایگزین", max_length=200, blank=True,
                                   help_text="خالی بگذارید تا عبارت یا لینک حذف شود.")

    class Meta:
        unique_together = [("channel", "keyword")]
        verbose_name = "کلمه کلیدی کانال"
        verbose_name_plural = "کلمات کلیدی کانال‌ها"

    def __str__(self):
        return self.keyword or self.get_kind_display()

    def _check_limit(self, using):
        keywords = type(self).objects.using(using)
        if self.pk and keywords.filter(pk=self.pk, channel_id=self.channel_id).exists():
            return
        if keywords.filter(channel_id=self.channel_id).count() >= self.MAX_PER_CHANNEL:
            raise ValidationError("هر کانال حداکثر ۱۰ کلمه کلیدی دارد.")

    def clean(self):
        super().clean()
        if self.kind == self.Kind.LINKS:
            if self.keyword:
                raise ValidationError({"keyword": "برای همهٔ لینک‌ها این کادر را خالی بگذارید."})
        elif not self.keyword.strip():
            raise ValidationError({"keyword": "عبارت یا لینک را وارد کنید."})
        if self.kind == self.Kind.HINT and self.replacement:
            raise ValidationError({"replacement": "برای جایگزینی، کاربرد «عبارت یا لینک مشخص» را انتخاب کنید."})
        if self.channel_id:
            self._check_limit(router.db_for_write(type(self), instance=self))

    def save(self, *args, **kwargs):
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            channel_model = self._meta.get_field("channel").related_model
            channel_model.objects.using(using).select_for_update().get(pk=self.channel_id)
            self._check_limit(using)
            super().save(*args, **kwargs)


class LineStat(TimeStampedModel):
    class Verdict(models.TextChoices):
        UNKNOWN = "unknown", "نامشخص"
        SIGNATURE = "signature", "امضا"
        CONTENT = "content", "محتوا"

    class DecidedBy(models.TextChoices):
        NONE = "", "—"
        ADMIN = "admin", "مدیر"
        LLM = "llm", "مدل زبانی"

    channel = models.ForeignKey("bots.Channel", verbose_name="کانال", on_delete=models.CASCADE, related_name="line_stats")
    line_hash = models.CharField("اثر انگشت خط", max_length=40)
    skeleton = models.CharField("ساختار متن", max_length=300)
    sample = models.CharField("نمونه", max_length=300)
    count = models.PositiveIntegerField("تعداد پیام", default=0)
    tail_count = models.PositiveIntegerField("در انتهای پیام", default=0)
    head_count = models.PositiveIntegerField("در ابتدای پیام", default=0)
    verdict = models.CharField("برچسب", max_length=10, choices=Verdict.choices, default=Verdict.UNKNOWN)
    decided_by = models.CharField("تصمیم‌گیرنده", max_length=10, choices=DecidedBy.choices, blank=True, default="")
    last_seen = models.DateTimeField("آخرین مشاهده", null=True, blank=True)

    class Meta:
        unique_together = [("channel", "line_hash")]
        indexes = [models.Index(fields=["channel", "verdict"])]
        verbose_name = "آمار خط"
        verbose_name_plural = "آمار خطوط (یادگیری امضا)"

    def __str__(self):
        return self.sample[:60]


class MLWeights(TimeStampedModel):
    name = models.CharField(max_length=50, unique=True)
    weights = models.JSONField()
    samples = models.PositiveIntegerField(default=0)


class MessageFingerprint(models.Model):
    class Origin(models.TextChoices):
        PUBLISHED = "published", "منتشر شده توسط ما"
        MANUAL = "manual", "ارسال دستی مدیر"
        CANDIDATE = "candidate", "در حال انتشار"
        PENDING = "pending", "در انتظار تأیید"

    channel = models.ForeignKey("bots.Channel", on_delete=models.CASCADE, related_name="fingerprints")
    message_id = models.CharField(max_length=80)
    origin = models.CharField(max_length=10, choices=Origin.choices)
    text_hash = models.CharField(max_length=40)
    text_sample = models.CharField(max_length=800)
    numbers = models.JSONField(default=list)
    embedding = VectorField(dimensions=settings.EMBEDDING_DIM)
    embedding_model = models.CharField(max_length=100)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("channel", "message_id")]
        indexes = [models.Index(fields=["channel", "created_at"]),
                   models.Index(fields=["channel", "text_hash"])]


class AdExample(TimeStampedModel):
    """Posts known to be ads. New posts similar to these are skipped. owner=None means global."""
    OWNER_LOOKUP = "owner"

    class Origin(models.TextChoices):
        ADMIN = "admin", "مدیر"
        AUTO = "auto", "خودکار (مدل زبانی)"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, verbose_name="مالک", on_delete=models.CASCADE)
    text = models.CharField("متن", max_length=800)
    text_hash = models.CharField("اثر انگشت متن", max_length=40)
    embedding = VectorField(dimensions=settings.EMBEDDING_DIM)
    embedding_model = models.CharField("مدل بردارسازی", max_length=100)
    origin = models.CharField("منبع", max_length=10, choices=Origin.choices)

    class Meta:
        unique_together = [("owner", "text_hash")]
        verbose_name = "نمونه تبلیغ"
        verbose_name_plural = "نمونه‌های تبلیغ"

    def __str__(self):
        return self.text[:60]


class PendingShare(TimeStampedModel):
    def __str__(self):
        return f"بررسی پیام شمارهٔ {self.pk}"

    OWNER_LOOKUP = "rule__owner"

    class Status(models.TextChoices):
        PENDING = "pending", "در انتظار"
        APPROVED = "approved", "تأیید شد"
        REJECTED = "rejected", "رد شد"
        EXPIRED = "expired", "منقضی شد"

    rule = models.ForeignKey("routing.CopyRule", on_delete=models.CASCADE, related_name="pending_shares",
                             verbose_name="قانون")
    source_message_id = models.CharField("شناسه پیام مبدأ", max_length=50)
    msg_data = models.JSONField()
    final_text = models.TextField("متن پیام جدید")
    fingerprint = models.OneToOneField(MessageFingerprint, null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name="pending")
    match = models.ForeignKey(MessageFingerprint, null=True, blank=True,
                              on_delete=models.SET_NULL, related_name="+")
    match_text = models.CharField("متن مشابه", max_length=800, blank=True)
    similarity = models.FloatField("شباهت")
    similar_count = models.PositiveIntegerField("تعداد کانال‌های مشابه دیگر", default=0)
    status = models.CharField("وضعیت", max_length=10, choices=Status.choices, default=Status.PENDING)
    notifier_bot = models.ForeignKey("bots.Bot", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    notify_message_id = models.CharField(max_length=50, blank=True)
    notifications = models.JSONField(default=list, blank=True)   # [{platform, chat_id, message_id}]
    decided_at = models.DateTimeField("زمان تصمیم", null=True, blank=True)
    decided_via = models.CharField("روش تصمیم‌گیری", max_length=20, blank=True)

    class Meta:
        verbose_name = "خبر تکراری"
        verbose_name_plural = "اخبار تکراری در انتظار تأیید"
