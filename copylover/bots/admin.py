from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db.models import F

from core.admin import OwnerScopedAdmin
from intelligence.models import ChannelKeyword
from platforms.base import PlatformError
from platforms.registry import get_client, get_client_class
from routing.models import AdKeyword, SignaturePattern
from .models import Bot, Branding, Channel


class BotAdminForm(forms.ModelForm):
    token = forms.CharField(
        label="توکن", required=False, widget=forms.PasswordInput(render_value=False),
        help_text="توکن رباتی را وارد کنید که در کانال مقصد اجازهٔ انتشار دارد. برای حفظ توکن فعلی در زمان ویرایش، خالی بگذارید.")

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

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        if request.user.is_superuser:
            initial.setdefault("owner", request.user.pk)
        return initial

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


class BrandingForm(forms.ModelForm):
    class Meta:
        model = Branding
        fields = "__all__"
        help_texts = {
            "logo": "در مبدأ، فایل مرجع برای تشخیص لوگو. در مقصد، لوگویی که روی عکس منتشر می‌شود.",
            "apply_logo": "در مقصد، لوگوهای پیدا‌شده را جایگزین می‌کند. در عکس بدون تطابق، لوگو در جای انتخابی درج می‌شود.",
        }


class BrandingInline(admin.StackedInline):
    model = Branding
    form = BrandingForm
    can_delete = False
    extra = 1
    max_num = 1


class SignatureInline(admin.TabularInline):
    model = SignaturePattern
    fields = ("pattern", "is_regex", "is_active")
    extra = 0


class ChannelKeywordInline(admin.TabularInline):
    model = ChannelKeyword
    max_num = ChannelKeyword.MAX_PER_CHANNEL
    extra = 0


class AdKeywordInline(admin.TabularInline):
    model = AdKeyword
    fields = ("keyword",)
    extra = 0

    def get_queryset(self, request):
        return super().get_queryset(request).filter(owner_id=F("channel__owner_id"))


class ChannelAdminForm(forms.ModelForm):
    watch_public = forms.BooleanField(
        label="پایش پیام‌های جدید", required=False,
        help_text="برای مبدأ عمومی روشن کنید. ارسال پس از ذخیره و ساخت قانون فعال شروع می‌شود.",
    )

    class Meta:
        model = Channel
        fields = "__all__"
        help_texts = {
            "external_id": "برای مبدأ عمومی، @username یا لینک کانال. برای مقصد، شناسه عددی یا نام کاربری قابل‌ارسال.",
            "source_mode": "برای مقصد، دریافت مستقیم توسط ربات را بگذارید. برای مبدأ عمومی، روش پیام‌رسان را انتخاب کنید.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["watch_public"] = self.instance.watch_started_at is not None

    def clean(self):
        data = super().clean()
        if data.get("watch_public") and data.get("source_mode") not in Channel.AUTOMATIC_SOURCES:
            self.add_error("watch_public", "برای روشن‌کردن پایش، یک روش دریافت عمومی انتخاب کنید.")
        return data


@admin.register(Channel)
class ChannelAdmin(OwnerScopedAdmin):
    form = ChannelAdminForm
    list_display = ("title", "bot", "external_id", "source_mode", "watching")
    list_filter = ("bot__platform", "source_mode")
    search_fields = ("title", "external_id", "username")
    inlines = [BrandingInline, SignatureInline, ChannelKeywordInline, AdKeywordInline]
    readonly_fields = ("watch_started_at",)
    fieldsets = (
        (None, {"fields": ("title", "bot", "external_id", "source_mode", "watch_public", "watch_started_at")}),
        ("جزئیات کانال", {"fields": ("topic", "username"), "classes": ("collapse",)}),
    )
    actions = ["sync_from_platform", "start_watching", "stop_watching"]

    def get_inlines(self, request, obj):
        return [BrandingInline] if obj is None else super().get_inlines(request, obj)

    @admin.display(description="پایش عمومی")
    def watching(self, obj):
        if obj.source_mode in Channel.AUTOMATIC_SOURCES:
            return "روشن" if obj.watch_started_at else "خاموش"
        return "—"

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        obj.set_watching(form.cleaned_data["watch_public"])

    def save_formset(self, request, form, formset, change):
        if formset.model is not AdKeyword:
            return super().save_formset(request, form, formset, change)
        keywords = formset.save(commit=False)
        for keyword in formset.deleted_objects:
            keyword.delete()
        for keyword in keywords:
            keyword.owner_id = form.instance.owner_id
            keyword.save()
        formset.save_m2m()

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
