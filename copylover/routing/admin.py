from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html
from django.utils import timezone
from django.views.decorators.http import require_POST

from bots.models import Channel, Platform
from core.admin import OwnerScopedAdmin
from intelligence import feedback
from intelligence.llm import enabled as ai_enabled
from pipeline.context import Context, Skip
from pipeline.runner import analyze_text, format_for_destination
from pipeline.steps import filters
from pipeline.steps.ads import approval_key
from pipeline.steps.publish import split_text
from platforms.base import IncomingMessage, MediaType
from platforms.registry import get_client_class
from .models import AdApproval, AdKeyword, CopyRule, MessageLog, SignaturePattern


class RulePreviewForm(forms.Form):
    text = forms.CharField(label="متن یا کپشن نمونه", widget=forms.Textarea(attrs={"rows": 6}),
                           max_length=16000, required=False)
    media_type = forms.ChoiceField(label="نوع فایل همراه", choices=[
        (MediaType.NONE, "بدون فایل"), (MediaType.PHOTO, "عکس"),
        (MediaType.VIDEO, "ویدیو"), (MediaType.DOCUMENT, "سند"),
    ])


class CopyRuleAdminForm(forms.ModelForm):
    class Meta:
        model = CopyRule
        fields = "__all__"
        help_texts = {
            "source": "کانال کپی را انتخاب کنید. برای هر مقصد یک قانون جدا بسازید.",
            "destination": "کانال کاربر که پیام را دریافت می‌کند.",
            "mode": "«فقط متن» پیام‌های رسانه‌دار را رد می‌کند. برای ارسال متن کپشن بدون فایل، گزینه متن و کپشن را انتخاب کنید.",
            "logo_action": "در «جایگزینی»، هر لوگوی شناسایی‌شده با لوگوی هم‌شمارهٔ مقصد عوض می‌شود. جای خالی در مقصد یعنی فقط حذف همان لوگو. "
                           "در «حذف»، همهٔ لوگوهای شناسایی‌شده پاک می‌شوند. در هر دو حالت عکس بدون تطابق دست‌نخورده می‌ماند.",
            "use_llm": "اگر حذف تبلیغات روشن باشد، متن پست‌های عمومی برای تشخیص تبلیغ به سرویس مدل زبانی ارسال می‌شود. برای محتوای خصوصی خاموش کنید.",
        }


@admin.register(CopyRule)
class CopyRuleAdmin(OwnerScopedAdmin):
    form = CopyRuleAdminForm
    list_display = ("source", "destination", "mode", "dedup_policy", "is_active", "source_status", "preview_link")
    list_select_related = ("source__bot", "destination__bot")
    change_form_template = "admin/rule_change.html"
    list_filter = ("mode", "dedup_policy", "is_active")
    list_editable = ("is_active",)
    fieldsets = (
        (None, {"fields": ("source", "source_status", "destination", "mode", "is_active", "skip_ads",
                           "use_llm", "ai_status", "replace_signature")}),
        ("ظاهر پیام در این مقصد", {"fields": ("prefix", "suffix", "replacements", "logo_action")}),
        ("تنظیمات پیشرفته", {"fields": ("sync_edits", "dedup_policy", "dedup_window_days",
                                        "dedup_threshold"), "classes": ("collapse",)}),
    )
    readonly_fields = ("ai_status", "source_status")

    @admin.display(description="وضعیت مبدأ")
    def source_status(self, obj):
        if not obj or not obj.source_id:
            return "برای ارسال، پایش مبدأ عمومی را در بخش کانال‌ها روشن کنید."
        source = obj.source
        if source.watch_warning:
            return "⚠ " + source.watch_warning
        if source.source_mode in Channel.AUTOMATIC_SOURCES and not source.watch_started_at:
            return "پایش مبدأ خاموش است."
        return "—"

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        if initial.get("source") and not initial.get("destination") and not request.user.is_superuser:
            destinations = list(Channel.objects.filter(
                owner=request.user, source_mode=Channel.SourceMode.BOT, bot__is_active=True,
            ).values_list("pk", flat=True)[:2])
            if len(destinations) == 1:
                initial["destination"] = destinations[0]
        return initial

    def save_model(self, request, obj, form, change):
        source = obj.source
        if (not change and obj.is_active and source.watch_started_at
                and not source.outgoing_rules.filter(is_active=True).exists()):
            # A public source may have been saved days before its first connection.
            source.watch_started_at = timezone.now()
            source.save(update_fields=["watch_started_at"])
        super().save_model(request, obj, form, change)

    def get_urls(self):
        return [path("<int:pk>/preview/", self.admin_site.admin_view(self.preview),
                     name="preview_copyrule")] + super().get_urls()

    @admin.display(description="پیش‌نمایش")
    def preview_link(self, obj):
        return format_html('<a href="{}">آزمایش قانون</a>', reverse("admin:preview_copyrule", args=[obj.pk]))

    def preview(self, request, pk):
        rule = get_object_or_404(self.get_queryset(request), pk=pk)
        if not self.has_view_or_change_permission(request, rule):
            raise PermissionDenied
        form = RulePreviewForm(request.POST if request.method == "POST" else None,
                               initial={"media_type": MediaType.NONE})
        result = None
        if form.is_valid():
            msg = IncomingMessage(rule.source.bot.platform, rule.source.external_id, "channel", "preview",
                                  source_mode=rule.source.source_mode, **form.cleaned_data)
            ctx = Context(rule, msg, fp_failed=True)
            rule.use_llm = False
            try:
                filters.run(ctx)
                analyze_text(ctx)
                format_for_destination(ctx)
            except Skip as exc:
                result = {"blocked": exc.reason.startswith("ad_"), "skipped": True}
            else:
                client = get_client_class(rule.destination.bot.platform)
                has_media = msg.media_type != MediaType.NONE and rule.mode != CopyRule.Mode.CLEAN_TEXT
                caption = ctx.text if has_media and len(ctx.text) <= client.caption_limit else None
                result = {"parts": [] if caption is not None or not ctx.text else split_text(ctx.text, client.text_limit),
                          "caption": caption, "has_media": has_media}
        return TemplateResponse(request, "admin/rule_preview.html", {
            **self.admin_site.each_context(request), "title": "پیش‌نمایش قانون کپی",
            "rule": rule, "form": form, "result": result,
        })

    @admin.display(description="وضعیت هوش مصنوعی سرور")
    def ai_status(self, obj):
        return "تنظیم شده" if ai_enabled() else "سرویس مدل زبانی تنظیم نشده است"

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        field = super().formfield_for_foreignkey(db_field, request, **kwargs)
        if db_field.name == "destination":
            field.queryset = field.queryset.filter(source_mode=Channel.SourceMode.BOT)
        elif db_field.name == "source":
            send_only = [p for p in Platform.values if not get_client_class(p).can_receive]
            field.queryset = field.queryset.exclude(source_mode=Channel.SourceMode.BOT, bot__platform__in=send_only)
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


@admin.register(AdApproval)
class AdApprovalAdmin(OwnerScopedAdmin):
    owner_lookup = "rule__owner"
    list_display = ("rule", "sample", "created_at")
    readonly_fields = ("rule", "sample", "created_at")
    search_fields = ("sample",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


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
    list_display = ("rule", "preview", "status_badge", "skip_description", "review_link", "timestamp")
    list_select_related = ("rule__source__bot", "rule__destination__bot")
    list_filter = (AdReviewFilter, "status", "created_at")
    ordering = ("-created_at",)
    change_form_template = "admin/message_review.html"
    search_fields = ("preview",)
    actions = ["wrong_removals", "mark_ads"]
    fields = readonly_fields = (
        "log_number", "timestamp", "updated_at", "rule", "source_message_id", "source_label",
        "dest_message_id", "status_badge", "skip_description", "error", "has_media",
        "is_split", "removed_lines", "logo_summary", "preview",
    )

    @admin.display(description="شناسهٔ گزارش")
    def log_number(self, obj):
        return obj.pk

    @admin.display(description="نتیجهٔ بررسی لوگو و فایل")
    def logo_summary(self, obj):
        return obj.logo_report() or "—"

    @admin.display(description="وضعیت", ordering="status")
    def status_badge(self, obj):
        return format_html('<span class="cl-badge cl-{}">{}</span>', obj.status, obj.get_status_display())

    @admin.display(description="زمان ثبت", ordering="created_at")
    def timestamp(self, obj):
        local = timezone.localtime(obj.created_at)
        return format_html('<time class="cl-time" datetime="{}">{}</time>',
                           local.isoformat(), local.strftime("%Y/%m/%d %H:%M"))

    @admin.display(description="روش دریافت")
    def source_label(self, obj):
        return dict(Channel.SourceMode.choices).get(obj.source_mode, "نامشخص")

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
        from pipeline.services import current_source
        from pipeline.tasks import publish_message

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
            key = approval_key(msg.text)
            remember = request.POST.get("remember") == "1" and key and not log.skip_reason.startswith("ad_keyword:")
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
        if remember:
            AdApproval.objects.get_or_create(rule=rule, fingerprint=key, defaults={"sample": msg.text[:400]})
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
            "pin_notice": "اعلان سنجاق شدن پیام",
            "ad_sticker": "تطابق با استیکر تبلیغاتی مبدأ، کل پیام رد شد",
            "ad_similar": "مشابه نمونهٔ تبلیغ",
            "empty_without_links": "بعد از حذف لینک‌ها، متنی برای ارسال باقی نماند",
            "empty_after_strip": "پس از پاک‌سازی، متنی باقی نماند",
            "eitaa_media_unavailable": "فایل در پیش‌نمایش عمومی ایتا در دسترس نبود. برای جلوگیری از ارسال ناقص، پیام رد شد.",
            "logo_only": "همهٔ فایل‌ها با نمونه‌های لوگو مطابق بودند و پیامی برای ارسال باقی نماند",
            "empty": "پیام بدون متن",
            "dup_of_pending": "تکرار پیام در انتظار تأیید",
            "duplicate_pending": "در انتظار بررسی شباهت",
            "duplicate": "پیام تکراری",
            "unsupported_type": "نوع پیام پشتیبانی نمی‌شود",
            "mode_text_only": "فقط پیام‌های متنی مجازند",
            "mode_media_only": "فقط پیام‌های رسانه‌دار مجازند",
            "inactive_rule_or_bot": "قانون یا ربات غیرفعال است",
            "source_mode_changed": "روش دریافت تغییر کرده است",
            "rejected_by_admin": "رد شده توسط مدیر",
            "pending_expired": "پایان مهلت تأیید",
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
                self.message_user(request, "سرویس بردارسازی در دسترس نیست؛ بعداً تلاش کنید", messages.ERROR)
                break
        self.message_user(request, f"{done} نمونه تبلیغ ثبت شد")
