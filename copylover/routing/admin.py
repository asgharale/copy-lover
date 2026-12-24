from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import path, reverse
from django.utils.html import format_html
from django.utils import timezone
from django.views.decorators.http import require_POST

from bots.models import Channel
from core.admin import OwnerScopedAdmin
from intelligence import feedback
from intelligence.llm import enabled as ai_enabled
from .models import AdKeyword, CopyRule, MessageLog, SignaturePattern


class CopyRuleAdminForm(forms.ModelForm):
    class Meta:
        model = CopyRule
        fields = "__all__"
        help_texts = {
            "use_llm": "اگر حذف تبلیغات روشن باشد، متن پست‌های عمومی برای تشخیص تبلیغ به سرویس مدل زبانی ارسال می‌شود. برای محتوای خصوصی خاموش کنید.",
        }


@admin.register(CopyRule)
class CopyRuleAdmin(OwnerScopedAdmin):
    form = CopyRuleAdminForm
    list_display = ("source", "destination", "mode", "dedup_policy", "is_active")
    list_filter = ("mode", "dedup_policy", "is_active")
    list_editable = ("is_active",)
    fieldsets = (
        (None, {"fields": ("source", "destination", "mode", "is_active", "skip_ads",
                           "use_llm", "ai_status", "replace_signature")}),
        ("تنظیمات پیشرفته", {"fields": ("sync_edits", "dedup_policy", "dedup_window_days",
                                        "dedup_threshold"), "classes": ("collapse",)}),
    )
    readonly_fields = ("ai_status",)

    @admin.display(description="وضعیت هوش مصنوعی سرور")
    def ai_status(self, obj):
        return "تنظیم شده" if ai_enabled() else "سرویس مدل زبانی تنظیم نشده است"

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        field = super().formfield_for_foreignkey(db_field, request, **kwargs)
        if db_field.name == "destination":
            field.queryset = field.queryset.filter(source_mode=Channel.SourceMode.BOT)
        return field


@admin.register(SignaturePattern)
class SignaturePatternAdmin(OwnerScopedAdmin):
    owner_lookup = "source__owner"
    list_display = ("pattern", "source", "is_regex", "is_active")
    list_filter = ("is_active",)


@admin.register(AdKeyword)
class AdKeywordAdmin(OwnerScopedAdmin):
    list_display = ("keyword", "channel", "owner")

    def get_queryset(self, request):
        qs = admin.ModelAdmin.get_queryset(self, request)
        if request.user.is_superuser:
            return qs
        return qs.filter(Q(owner=request.user) | Q(owner__isnull=True))   # global ones: read-only

    def _locked(self, request, obj):
        return obj is not None and obj.owner_id is None and not request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return False if self._locked(request, obj) else super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False if self._locked(request, obj) else super().has_delete_permission(request, obj)


class AdReviewFilter(admin.SimpleListFilter):
    title = "بازبینی تبلیغات"
    parameter_name = "review"

    def lookups(self, request, model_admin):
        return [("ads", "تبلیغات قابل بازبینی")]

    def queryset(self, request, queryset):
        if self.value() == "ads":
            return queryset.filter(status="skipped", review_data__isnull=False)
        return queryset


@admin.register(MessageLog)
class MessageLogAdmin(OwnerScopedAdmin):
    owner_lookup = "rule__owner"
    list_display = ("rule", "preview", "status", "skip_description", "review_link", "created_at")
    list_filter = (AdReviewFilter, "status")
    ordering = ("-created_at",)
    change_form_template = "admin/message_review.html"
    search_fields = ("preview",)
    readonly_fields = [f.name for f in MessageLog._meta.fields if f.name != "review_data"]
    fields = readonly_fields
    actions = ["wrong_removals", "mark_ads"]

    @admin.display(description="بازبینی")
    def review_link(self, obj):
        if obj.review_data and obj.status == "skipped":
            return format_html('<a href="{}">بررسی و ارسال</a>',
                               reverse("admin:routing_messagelog_change", args=[obj.pk]))
        return "—"

    def get_urls(self):
        return [path("<int:pk>/approve/", self.admin_site.admin_view(require_POST(self.approve_ad)),
                     name="approve_ad")] + super().get_urls()

    def change_view(self, request, object_id, form_url="", extra_context=None):
        return super().change_view(request, object_id, form_url, {
            **(extra_context or {}), "can_approve": request.user.has_perm("routing.change_copyrule"),
        })

    def approve_ad(self, request, pk):
        from pipeline.context import Context, Skip
        from pipeline.runner import analyze_text
        from pipeline.services import current_source
        from pipeline.steps import filters
        from pipeline.tasks import publish_message
        from platforms.base import IncomingMessage

        if not self.has_view_permission(request) or not request.user.has_perm("routing.change_copyrule"):
            raise PermissionDenied
        back = redirect(reverse("admin:routing_messagelog_changelist") + "?review=ads")
        with transaction.atomic():
            log = get_object_or_404(self.get_queryset(request).select_for_update(), pk=pk)
            data, rule = log.review_data, log.rule
            if not data or log.status != "skipped" or not log.skip_reason.startswith("ad_"):
                self.message_user(request, "این پیام قبلاً بررسی شده یا قابل ارسال نیست.", messages.WARNING)
                return back
            msg = IncomingMessage.from_dict(data["message"])
            if (not rule.is_active or not rule.destination.bot.is_active or not current_source(rule, msg)
                    or rule.source_id != data["source"] or rule.destination_id != data["destination"]
                    or rule.destination.external_id != data["chat"] or rule.destination.bot_id != data["bot"]):
                self.message_user(request, "پایش یا مسیر ارسال تغییر کرده یا غیرفعال است.", messages.ERROR)
                return back
            ctx = Context(rule, msg)
            try:
                filters.run(ctx)
                analyze_text(ctx, approved_ad=True)
            except Skip:
                self.message_user(request, "با تنظیمات فعلی، محتوایی برای ارسال باقی نماند.", messages.WARNING)
                return back
            log.status = "pending"
            log.review_data = None
            log.save(update_fields=["status", "review_data", "updated_at"])
        try:
            publish_message.delay(log.pk, data["message"], ctx.text)
        except Exception:
            MessageLog.objects.filter(pk=pk, status="pending", updated_at=log.updated_at).update(
                status="skipped", review_data=data, updated_at=timezone.now())
            self.message_user(request, "اتصال به صف ارسال برقرار نشد. دوباره تلاش کنید.", messages.ERROR)
            return back
        self.message_user(request, "پیام برای انتشار به صف رفت. نتیجه را در گزارش پیام‌ها ببینید.")
        return back

    @admin.display(description="دلیل رد")
    def skip_description(self, log):
        reason, _, detail = log.skip_reason.partition(":")
        if reason == "ad_keyword":
            return f"کلمهٔ تبلیغاتی ({detail})"
        return {
            "ad_llm": "تبلیغ طبق تشخیص هوش مصنوعی",
            "ad_signals": "نشانه‌های تبلیغ",
            "ad_similar": "مشابه نمونهٔ تبلیغ",
            "empty_without_links": "بعد از حذف لینک‌ها، متنی برای ارسال باقی نماند",
        }.get(reason, log.skip_reason) or "—"

    def has_add_permission(self, request):
        return False

    @admin.action(description="خطوط حذف‌شده در این پیام‌ها امضا نبودند (یادگیری)")
    def wrong_removals(self, request, queryset):
        for log in queryset.select_related("rule__source"):
            feedback.mark_wrong_removals(log)

    @admin.action(description="این پیام‌ها تبلیغ بودند (یادگیری)")
    def mark_ads(self, request, queryset):
        from intelligence.embeddings import AITransientError
        done = 0
        for log in queryset.select_related("rule"):
            try:
                done += feedback.mark_ad(log)
            except AITransientError:
                self.message_user(request, "سرویس embedding در دسترس نیست؛ بعداً تلاش کنید", messages.ERROR)
                break
        self.message_user(request, f"{done} نمونه تبلیغ ثبت شد")
