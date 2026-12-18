from django.contrib import admin, messages
from django.db.models import Q

from core.admin import OwnerScopedAdmin
from intelligence import feedback
from .models import AdKeyword, CopyRule, MessageLog, SignaturePattern


@admin.register(CopyRule)
class CopyRuleAdmin(OwnerScopedAdmin):
    list_display = ("source", "destination", "mode", "dedup_policy", "is_active")
    list_filter = ("mode", "dedup_policy", "is_active")
    list_editable = ("is_active",)
    fieldsets = (
        (None, {"fields": ("source", "destination", "mode", "is_active")}),
        ("پردازش", {"fields": ("skip_ads", "replace_signature", "sync_edits", "use_llm")}),
        ("تشخیص خبر تکراری", {"fields": ("dedup_policy", "dedup_window_days", "dedup_threshold")}),
    )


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


@admin.register(MessageLog)
class MessageLogAdmin(OwnerScopedAdmin):
    owner_lookup = "rule__owner"
    list_display = ("rule", "preview", "status", "skip_reason", "created_at")
    list_filter = ("status",)
    search_fields = ("preview",)
    readonly_fields = [f.name for f in MessageLog._meta.fields]
    actions = ["wrong_removals", "mark_ads"]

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
