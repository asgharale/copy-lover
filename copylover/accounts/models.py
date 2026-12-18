from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q

from core.models import TimeStampedModel
from core.phone import normalize_phone


class User(AbstractUser):
    phone = models.CharField("شماره موبایل", max_length=20, unique=True, null=True, blank=True,
                             help_text="برای شناسایی در ربات‌ها، مثلاً 09121234567")

    def clean(self):
        super().clean()
        if self.phone:
            norm = normalize_phone(self.phone)
            if not norm:
                raise ValidationError({"phone": "شماره موبایل نامعتبر است."})
            self.phone = norm

    def save(self, *args, **kwargs):
        self.phone = normalize_phone(self.phone) if self.phone else None
        with transaction.atomic():
            previous = (User.objects.select_for_update().filter(pk=self.pk)
                        .values("phone", "is_staff", "is_active").first()) if self.pk else None
            super().save(*args, **kwargs)
            if previous:
                updated = kwargs.get("update_fields")
                if any((updated is None or field in updated) and previous[field] != getattr(self, field)
                       for field in previous):
                    self.chat_identities.update(verified_at=None)


class Account(User):
    """Self-service page: a customer edits only their own record."""
    class Meta:
        proxy = True
        verbose_name = "حساب من"
        verbose_name_plural = "حساب من"


class ChatIdentity(TimeStampedModel):
    class Platform(models.TextChoices):
        BALE = "bale", "بله"
        TELEGRAM = "telegram", "تلگرام"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="chat_identities")
    platform = models.CharField("پیام‌رسان", max_length=20, choices=Platform.choices)
    username = models.CharField("نام کاربری", max_length=64, blank=True,
                                help_text="اختیاری؛ اگر پر شود باید با نام کاربری فرد هنگام ورود یکی باشد")
    chat_id = models.CharField("شناسه عددی", max_length=32, blank=True,
                               help_text="اختیاری؛ اگر پر شود فقط همین کاربر می‌تواند وارد شود")
    verified_at = models.DateTimeField("زمان تأیید", null=True, blank=True, editable=False)

    class Meta:
        unique_together = [("user", "platform")]
        constraints = [models.UniqueConstraint(fields=["platform", "chat_id"], condition=~Q(chat_id=""),
                                               name="uniq_platform_chat")]
        verbose_name = "حساب پیام‌رسان"
        verbose_name_plural = "حساب‌های پیام‌رسان"

    def __str__(self):
        return f"{self.get_platform_display()} / {self.chat_id or self.username or '—'}"

    @property
    def verified(self) -> bool:
        return self.verified_at is not None

    def save(self, *args, **kwargs):
        self.username = self.username.strip().lstrip("@").lower()
        self.chat_id = self.chat_id.strip()
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).values("platform", "chat_id", "username").first()
            updated = kwargs.get("update_fields")
            if previous and any((updated is None or field in updated) and previous[field] != getattr(self, field)
                                for field in previous):
                self.verified_at = None
                if updated is not None:
                    kwargs["update_fields"] = {*updated, "verified_at"}
        super().save(*args, **kwargs)
