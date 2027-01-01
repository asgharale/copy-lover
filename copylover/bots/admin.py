from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db.models import Count, F, Q
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from unfold.admin import StackedInline, TabularInline

from core.admin import OwnerScopedAdmin
from intelligence.models import ChannelKeyword
from platforms.base import PlatformError
from platforms.registry import get_client, get_client_class
from routing.models import AdKeyword, CopyRule, MessageLog, SignaturePattern
from .models import Bot, Branding, Channel
from .public_sources import PREVIEWS, validate_preview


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
                self.message_user(request, f"{bot}: اتصال برقرار شد ({info.get('username', '')})")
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

    @admin.action(description="حذف وب‌هوک (دریافت دوره‌ای پیام‌ها)")
    def use_polling(self, request, queryset):
        for bot in queryset:
            try:
                get_client(bot.platform, bot.token).delete_webhook()
                self.message_user(request, f"{bot}: وب‌هوک حذف شد")
            except PlatformError as e:
                self.message_user(request, f"{bot}: {e}", messages.ERROR)


class BrandingForm(forms.ModelForm):
    def clean(self):
        data = super().clean()
        for field in Branding.PHOTO_FILTERS + Branding.GIF_FILTERS + Branding.STICKER_FILTERS:
            upload = data.get(field)
            if not upload or field not in self.changed_data:
                continue
            from intelligence.caption_media import validate_reference
            try:
                validate_reference(upload, field in Branding.GIF_FILTERS)
            except ValidationError as exc:
                self.add_error(field, exc)
        return data

    class Meta:
        model = Branding
        fields = "__all__"
        labels = {"caption_photo_1": "استیکر ثابت یا عکس ۱", "caption_photo_2": "استیکر ثابت یا عکس ۲",
                  **dict(zip(Branding.LOGO_FIELDS, ("لوگوی ۱", "لوگوی ۲", "لوگوی ۳", "لوگوی ۴")))}
        widgets = {name: forms.ClearableFileInput(attrs={"accept": "image/gif" if name in Branding.GIF_FILTERS
                                                         else "image/png,image/webp,image/jpeg"})
                   for name in Branding.PHOTO_FILTERS + Branding.GIF_FILTERS + Branding.STICKER_FILTERS + Branding.LOGO_FIELDS}
        help_texts = {
            "apply_logo": "فقط در حالت «طبق تنظیمات کانال مقصد» اثر دارد. اگر روشن باشد، جایگزینی هم‌شماره انجام می‌شود. "
                          "روی عکس بدون تطابق، لوگوی ۱ مقصد در جای انتخابی درج می‌شود، اگر آن را بارگذاری کرده باشید.",
        }


class BrandingInline(StackedInline):
    model = Branding
    form = BrandingForm
    can_delete = False
    extra = 1
    max_num = 1
    verbose_name_plural = "رسانه و امضای کانال"
    fieldsets = (
        ("کانال مبدأ · رد کامل پیام استیکر تبلیغاتی", {
            "description": "تا سه نمونهٔ اختیاری از استیکر ثابت بگذارید. فقط استیکرها بررسی می‌شوند. در صورت تطابق، حتی متن هم ارسال نمی‌شود. "
                           "برای حذف، گزینهٔ پاک کردن را بزنید و ذخیره کنید. برای جایگزینی، فایل جدید انتخاب کنید.",
            "fields": Branding.STICKER_FILTERS,
        }),
        ("کانال مبدأ · حذف فایل تکراری و ارسال فقط متن", {
            "description": "دو استیکر ثابت یا عکس کامل و دو گیف، هر فایل تا ۸ مگابایت. برای تعویض، فایل جدید انتخاب کنید و ذخیره کنید. "
                           "برای مقصد ایتا فقط اولین فایل آلبوم با کپشن ارسال می‌شود. اگر با نمونه مطابقت داشته باشد، فقط متن می‌ماند. "
                           "در مقصدهای دیگر فقط فایل‌های مطابق حذف می‌شوند. پیام خالی ارسال نمی‌شود. "
                           "برای غیرفعال کردن، نمونه‌ها را پاک کنید. برای حفظ سایر عکس‌ها و فیلم‌ها، نوع پیام قانون را «همه» بگذارید.",
            "fields": (Branding.PHOTO_FILTERS, Branding.GIF_FILTERS),
        }),
        ("امضا و ویرایش لوگوی داخل عکس", {
            "description": "در مبدأ، نمونهٔ هر لوگو را با کمترین حاشیه بگذارید. در مقصد، جایگزین آن را در همان شماره بگذارید. "
                           "مثلاً در حالت «جایگزینی»، لوگوی ۲ مبدأ با لوگوی ۲ مقصد عوض می‌شود. اگر جای ۲ مقصد خالی باشد، "
                           "فقط لوگوی ۲ مبدأ پاک می‌شود. شماره‌ها با حذف یک فایل جابه‌جا نمی‌شوند. رفتار را در قانون کپی انتخاب کنید.",
            "fields": ("signature", *Branding.LOGO_FIELDS, "logo_position", "apply_logo"),
        }),
    )


class SignatureInline(TabularInline):
    model = SignaturePattern
    fields = ("pattern", "is_regex", "is_active")
    extra = 0


class ChannelKeywordInline(TabularInline):
    model = ChannelKeyword
    max_num = ChannelKeyword.MAX_PER_CHANNEL
    extra = 0


class AdKeywordInline(TabularInline):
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
            "external_id": "برای مبدأ عمومی، نام کاربری یا پیوند کانال را وارد کنید. برای مقصد، شناسهٔ عددی یا نام کاربری قابل‌ارسال را بنویسید.",
            "source_mode": "برای مقصد، دریافت مستقیم توسط ربات را بگذارید. برای مبدأ عمومی، روش پیام‌رسان را انتخاب کنید.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["watch_public"] = self.instance.watch_started_at is not None

    def clean(self):
        data = super().clean()
        if data.get("watch_public") and data.get("source_mode") not in Channel.AUTOMATIC_SOURCES:
            self.add_error("watch_public", "برای روشن‌کردن پایش، یک روش دریافت عمومی انتخاب کنید.")
        mode = data.get("source_mode")
        value = data.get("external_id")
        if mode not in PREVIEWS:
            self.instance.watch_warning = ""
        if mode in PREVIEWS and value and (not self.instance.pk or
                {"external_id", "bot", "source_mode"}.intersection(self.changed_data) or
                (data.get("watch_public") and not self.instance.watch_started_at)):
            try:
                data["external_id"] = validate_preview(mode, value)
                self.instance.watch_warning = ""
            except ValidationError as exc:
                self.add_error("external_id", exc)
        return data


class ChannelRoleFilter(admin.SimpleListFilter):
    title = "نقش کانال"
    parameter_name = "role"

    def lookups(self, request, model_admin):
        return [("source", "کانال کپی (مبدأ)"), ("destination", "کانال کاربر (مقصد)")]

    def queryset(self, request, queryset):
        if self.value() == "source":
            return queryset.filter(~Q(source_mode=Channel.SourceMode.BOT) | Q(destination_count__gt=0))
        if self.value() == "destination":
            return queryset.filter(source_count__gt=0)
        return queryset


@admin.register(Channel)
class ChannelAdmin(OwnerScopedAdmin):
    form = ChannelAdminForm
    list_display = ("title", "role", "bot", "handle", "source_mode", "watching", "connect")
    list_filter = (ChannelRoleFilter, "bot__platform", "source_mode")
    list_select_related = ("bot",)

    def get_deleted_objects(self, objs, request):
        deleted, counts, missing, protected = super().get_deleted_objects(objs, request)
        # Logs are read-only. Allow them to cascade only with the customer's own rules.
        if MessageLog._meta.verbose_name in missing and request.user.has_perm("routing.delete_copyrule"):
            ids = [obj.pk for obj in objs if obj.owner_id == request.user.pk]
            rules = CopyRule.objects.filter(Q(source_id__in=ids) | Q(destination_id__in=ids))
            if len(ids) == len(objs) and not rules.exclude(owner=request.user).exists():
                missing.discard(MessageLog._meta.verbose_name)
        return deleted, counts, missing, protected

    @admin.display(description="شناسه کانال", ordering="external_id")
    def handle(self, obj):
        return format_html('<bdi dir="ltr">{}</bdi>', obj.external_id)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            destination_count=Count("outgoing_rules", distinct=True),
            active_count=Count("outgoing_rules", filter=Q(outgoing_rules__is_active=True), distinct=True),
            source_count=Count("incoming_rules", distinct=True),
        )

    @admin.display(description="نقش و ارتباط‌ها")
    def role(self, obj):
        roles = []
        if obj.destination_count or obj.source_mode != Channel.SourceMode.BOT:
            label = f"{obj.active_count} قانون فعال" if obj.destination_count else "بدون مقصد"
            roles.append(format_html('<span class="cl-badge cl-source">مبدأ · {}</span>', label))
        if obj.source_count:
            roles.append(format_html('<span class="cl-badge cl-copied">مقصد · {} مبدأ</span>', obj.source_count))
        return format_html_join(" ", "{}", ((role,) for role in roles)) if roles else "بدون اتصال"

    @admin.display(description="قانون جدید")
    def connect(self, obj):
        url = reverse("admin:routing_copyrule_add")
        if obj.source_mode != Channel.SourceMode.BOT:
            return format_html('<a href="{}?source={}">اتصال به مقصد</a>', url, obj.pk)
        if not get_client_class(obj.bot.platform).can_receive:
            return format_html('<a href="{}?destination={}">افزودن مبدأ</a>', url, obj.pk)
        return format_html('<a href="{}?source={}">اتصال به مقصد</a> · <a href="{}?destination={}">افزودن مبدأ</a>',
                           url, obj.pk, url, obj.pk)

    search_fields = ("title", "external_id", "username")
    inlines = [BrandingInline, SignatureInline, ChannelKeywordInline, AdKeywordInline]
    readonly_fields = ("watch_started_at", "watch_warning")
    fieldsets = (
        (None, {"fields": ("title", "bot", "external_id", "source_mode", "watch_public", "watch_started_at", "watch_warning")}),
        ("فعالیت مقصد", {"description": "این بخش فقط برای کانال مقصد است. خاموش کردن ارسال، پایش مبدأ را متوقف نمی‌کند. ساعت‌ها بر اساس وقت تهران هستند و بازهٔ شبانه می‌تواند از نیمه‌شب عبور کند.",
                           "fields": ("delivery_enabled", "quiet_start", "quiet_end")}),
        ("جزئیات کانال", {"fields": ("topic", "username"), "classes": ("collapse",)}),
    )
    actions = ["sync_from_platform", "start_watching", "stop_watching"]

    def get_inlines(self, request, obj):
        return [BrandingInline] if obj is None else super().get_inlines(request, obj)

    @admin.display(description="پایش عمومی")
    def watching(self, obj):
        if obj.source_mode in Channel.AUTOMATIC_SOURCES:
            if obj.watch_warning:
                return "⚠ " + obj.watch_warning
            if not obj.watch_started_at:
                return "خاموش"
            if not obj.destination_count:
                return "برای شروع، اتصال به مقصد را بزنید و قانون را ذخیره کنید."
            return "روشن" if obj.active_count else "متوقف تا فعال‌سازی قانون کپی"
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
        changed = 0
        for channel in queryset.filter(watch_started_at__isnull=True):
            try:
                validate_preview(channel.source_mode, channel.external_id)
            except ValidationError as exc:
                self.message_user(request, f"{channel.title} — {exc.messages[0]}", messages.ERROR)
                continue
            changed += channel.set_watching(True)
        self.message_user(request, f"پایش {changed} کانال آغاز شد.")

    @admin.action(permissions=["change"], description="توقف پایش عمومی")
    def stop_watching(self, request, queryset):
        changed = sum(channel.set_watching(False) for channel in queryset)
        self.message_user(request, f"پایش {changed} کانال متوقف شد.")

    @admin.action(permissions=["change"], description="بررسی اتصال مبدأ یا دریافت مشخصات کانال از ربات")
    def sync_from_platform(self, request, queryset):
        for ch in queryset.select_related("bot"):
            if ch.source_mode in PREVIEWS:
                try:
                    validate_preview(ch.source_mode, ch.external_id)
                except ValidationError as exc:
                    self.message_user(request, f"{ch}: {exc.messages[0]}", messages.ERROR)
                else:
                    Channel.objects.filter(pk=ch.pk, external_id=ch.external_id,
                                           source_mode=ch.source_mode).update(watch_warning="")
                    self.message_user(request, f"{ch}: خواندن مبدأ موفق بود. دسترسی ارسال به مقصد جداست.")
                continue
            if ch.source_mode != Channel.SourceMode.BOT:
                continue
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
