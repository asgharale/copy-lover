from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from core.admin import OwnerScopedAdmin
from platforms.base import PlatformError
from platforms.registry import get_client, get_client_class
from .models import Bot, Branding, Channel


class BotAdminForm(forms.ModelForm):
    token = forms.CharField(
        label="توکن", required=False, widget=forms.PasswordInput(render_value=False),
        help_text="هنگام ویرایش، برای حفظ توکن فعلی خالی بگذارید.")

    class Meta:
        model = Bot
        fields = "__all__"

    def clean_token(self):
        token = (self.cleaned_data.get("token") or "").strip()
        if not token:
            if self.instance.pk:
                return self.instance.token
            raise ValidationError("توکن الزامی است.")
        return token

    def clean(self):
        data = super().clean()
        platform, token = data.get("platform"), data.get("token")
        if platform and token and not self.errors:
            if not self.instance.pk or token != self.instance.token:
                try:
                    self._bot_info = get_client(platform, token).get_me()
                except PlatformError as e:
                    raise ValidationError(f"توکن نامعتبر است یا پلتفرم پاسخ نداد: {e}")
        return data


@admin.register(Bot)
class BotAdmin(OwnerScopedAdmin):
    form = BotAdminForm
    exclude = ("last_update_id",)
    readonly_fields = ("username", "webhook_url", "link_code")
    list_display = ("name", "platform", "username", "is_active", "created_at")
    list_filter = ("platform", "is_active")
    actions = ["test_connection", "set_webhook", "use_polling"]

    @admin.display(description="آدرس وب‌هوک")
    def webhook_url(self, obj):
        return obj.webhook_url if obj and obj.pk else "—"

    def save_model(self, request, obj, form, change):
        info = getattr(form, "_bot_info", None)
        if info:
            obj.username = info.get("username", "") or ""
        super().save_model(request, obj, form, change)

    @admin.action(description="تست اتصال")
    def test_connection(self, request, queryset):
        for bot in queryset:
            try:
                info = get_client(bot.platform, bot.token).get_me()
                self.message_user(request, f"{bot}: OK ({info.get('username', '')})")
            except PlatformError as e:
                self.message_user(request, f"{bot}: {e}", messages.ERROR)

    @admin.action(description="ثبت وب‌هوک")
    def set_webhook(self, request, queryset):
        for bot in queryset:
            if not get_client_class(bot.platform).can_receive:
                self.message_user(request, f"{bot}: این پلتفرم دریافت پیام ندارد", messages.WARNING)
                continue
            try:
                get_client(bot.platform, bot.token).set_webhook(bot.webhook_url)
                self.message_user(request, f"{bot}: وب‌هوک ثبت شد")
            except PlatformError as e:
                self.message_user(request, f"{bot}: {e}", messages.ERROR)

    @admin.action(description="حذف وب‌هوک (استفاده از polling)")
    def use_polling(self, request, queryset):
        for bot in queryset:
            try:
                get_client(bot.platform, bot.token).delete_webhook()
                self.message_user(request, f"{bot}: وب‌هوک حذف شد")
            except PlatformError as e:
                self.message_user(request, f"{bot}: {e}", messages.ERROR)


class BrandingInline(admin.StackedInline):
    model = Branding
    can_delete = False
    extra = 1
    max_num = 1


@admin.register(Channel)
class ChannelAdmin(OwnerScopedAdmin):
    list_display = ("title", "bot", "external_id", "username", "source_mode")
    list_filter = ("bot__platform", "source_mode")
    search_fields = ("title", "external_id", "username")
    inlines = [BrandingInline]
    readonly_fields = ("watch_started_at",)
    actions = ["sync_from_platform", "start_watching", "stop_watching"]

    @admin.action(permissions=["change"], description="شروع پایش عمومی از همین حالا")
    def start_watching(self, request, queryset):
        changed = sum(channel.set_watching(True) for channel in queryset)
        self.message_user(request, f"پایش {changed} کانال آغاز شد.")

    @admin.action(permissions=["change"], description="توقف پایش عمومی")
    def stop_watching(self, request, queryset):
        changed = sum(channel.set_watching(False) for channel in queryset)
        self.message_user(request, f"پایش {changed} کانال متوقف شد.")

    @admin.action(description="دریافت عنوان/شناسه از پلتفرم و بررسی دسترسی ربات")
    def sync_from_platform(self, request, queryset):
        for ch in queryset.select_related("bot").filter(source_mode=Channel.SourceMode.BOT):
            try:
                info = get_client(ch.bot.platform, ch.bot.token).get_chat(ch.external_id)
            except PlatformError as e:
                self.message_user(request, f"{ch}: {e}", messages.ERROR)
                continue
            ch.title = info.get("title") or ch.title
            ch.username = info.get("username") or ""
            if info.get("id") is not None:
                ch.external_id = str(info["id"])      # numeric id is stable across renames
            ch.save()
            self.message_user(request, f"{ch}: به‌روز شد")
