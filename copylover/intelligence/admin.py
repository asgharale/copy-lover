from django.contrib import admin

from core.admin import OwnerScopedAdmin
from pipeline.tasks import resolve_pending
from .models import AdExample, ChannelKeyword, LineStat, PendingShare


@admin.register(ChannelKeyword)
class ChannelKeywordAdmin(OwnerScopedAdmin):
    owner_lookup = "channel__owner"
    fields = ("channel", "kind", "keyword", "replacement")
    list_display = ("channel", "kind", "keyword", "replacement")
    list_filter = ("kind",)
    search_fields = ("keyword",)


@admin.register(LineStat)
class LineStatAdmin(OwnerScopedAdmin):
    owner_lookup = "channel__owner"
    list_display = ("sample", "channel", "count", "tail_count", "head_count", "verdict", "decided_by")
    list_filter = ("verdict", "decided_by", "channel")
    search_fields = ("sample",)
    ordering = ("-count",)
    readonly_fields = ("channel", "line_hash", "skeleton", "sample", "count", "tail_count",
                       "head_count", "decided_by", "last_seen")
    fields = readonly_fields + ("verdict",)
    actions = ["mark_signature", "mark_content", "mark_unknown"]

    def has_add_permission(self, request):
        return False

    def _mark(self, queryset, verdict, by):
        queryset.update(verdict=verdict, decided_by=by)

    @admin.action(description="این‌ها امضا هستند (حذف شوند)")
    def mark_signature(self, request, queryset):
        self._mark(queryset, LineStat.Verdict.SIGNATURE, LineStat.DecidedBy.ADMIN)

    @admin.action(description="این‌ها محتوا هستند (حذف نشوند)")
    def mark_content(self, request, queryset):
        self._mark(queryset, LineStat.Verdict.CONTENT, LineStat.DecidedBy.ADMIN)

    @admin.action(description="بازگرداندن به حالت نامشخص")
    def mark_unknown(self, request, queryset):
        self._mark(queryset, LineStat.Verdict.UNKNOWN, LineStat.DecidedBy.NONE)


@admin.register(PendingShare)
class PendingShareAdmin(OwnerScopedAdmin):
    owner_lookup = "rule__owner"
    list_display = ("rule", "similarity", "similar_count", "status", "created_at")
    list_filter = ("status",)
    readonly_fields = ("rule", "final_text", "match_text", "similarity", "similar_count",
                       "status", "decided_at", "decided_via", "created_at")
    fields = readonly_fields
    actions = ["approve", "reject"]

    def has_add_permission(self, request):
        return False

    @admin.action(description="✅ منتشر شود")
    def approve(self, request, queryset):
        for p in queryset.filter(status=PendingShare.Status.PENDING):
            resolve_pending.delay(p.pk, True, "panel")

    @admin.action(description="❌ رد شود")
    def reject(self, request, queryset):
        for p in queryset.filter(status=PendingShare.Status.PENDING):
            resolve_pending.delay(p.pk, False, "panel")


@admin.register(AdExample)
class AdExampleAdmin(OwnerScopedAdmin):
    list_display = ("text", "origin", "owner", "created_at")
    list_filter = ("origin",)
    readonly_fields = ("owner", "text", "text_hash", "origin", "embedding_model", "created_at")
    fields = readonly_fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False          # delete only: a wrong example makes good posts get skipped
