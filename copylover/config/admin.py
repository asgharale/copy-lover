from datetime import datetime, time, timedelta
from urllib.parse import urlencode

from unfold.sites import UnfoldAdminSite
from django.conf import settings
from django.contrib.admin.apps import AdminConfig
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.utils import timezone


CUSTOMER_MODELS = {
    ("bots", "Bot"), ("bots", "Channel"), ("routing", "CopyRule"),
    ("routing", "MessageLog"), ("routing", "AdKeyword"), ("routing", "AdApproval"), ("routing", "SignaturePattern"),
    ("intelligence", "ChannelKeyword"), ("intelligence", "PendingShare"), ("accounts", "Account"),
}


def customer_navigation(request):
    user = request.user
    return user.is_authenticated and not user.is_superuser and user.groups.filter(name="customers").exists()


PAGE_HELP = {
    "index": "ابتدا ربات و مقصد را ثبت کنید. برای هر مبدأ یک قانون کپی بسازید و پایش مبدأ را روشن کنید.",
    "login": "با نام کاربری و رمز حساب مدیریتی کپی‌لاور وارد شوید.",
    "bots_bot": "ربات با اجازهٔ انتشار، پیام را به مقصد می‌رساند. توکن را از پیام‌رسان بگیرید و پس از ذخیره، اتصال را آزمایش کنید.",
    "bots_channel": "مقصد کانال شماست. برای هر مبدأ عمومی، نام کاربری و روش دریافت را مشخص کنید. بعد از ذخیره، کانال را برای تنظیم کلمات و امضا باز کنید.",
    "routing_copyrule": "برای اتصال یک کانال کپی به چند کانال کاربر، برای هر مقصد یک قانون جدا بسازید. پس از ذخیره، متن نهایی را با پیش‌نمایش پیام بررسی کنید.",
    "routing_messagelog": "نتیجهٔ هر تلاش را اینجا ببینید. در «تبلیغات قابل بازبینی» پیام را باز کنید و اگر اشتباه رد شده، آن را برای انتشار تأیید کنید.",
    "routing_adkeyword": "وجود این عبارت در متن باعث رد کل پیام می‌شود. برای تغییر بخشی از متن، از کلمات کلیدی کانال استفاده کنید.",
    "routing_adapproval": "متن‌های تأییدشده برای همان قانون از تشخیص خودکار عبور می‌کنند. با حذف هر استثنا، بررسی عادی از سر گرفته می‌شود.",
    "routing_signaturepattern": "یک عبارت ثابت از امضای مبدأ بنویسید. با روشن بودن جایگزینی امضا، خط حاوی آن از پیام چندخطی حذف می‌شود.",
    "intelligence_channelkeyword": "برای هر مبدأ تا ۱۰ مورد ثبت کنید. مثلاً «خبر فوری» را به «آخرین خبر» تبدیل کنید. جایگزین خالی یعنی حذف. برای همهٔ لینک‌ها، کادر عبارت را خالی بگذارید.",
    "intelligence_linestat": "خطوط تکراری پیام‌های مستقیم را بررسی و مشخص کنید کدام خط امضا یا بخشی از متن اصلی است.",
    "intelligence_pendingshare": "خبرهای مشابه را با متن قبلی مقایسه کنید و دربارهٔ انتشار هر مورد تصمیم بگیرید.",
    "intelligence_adexample": "نمونه‌های تبلیغ برای مقایسه با پیام‌های دریافتی مستقیم استفاده می‌شوند. نمونه‌های اشتباه را بررسی کنید.",
    "accounts_user": "حساب کاربر و دسترسی‌های او را مدیریت کنید. برای ورود به پنل، دسترسی کارمندی لازم است.",
    "accounts_account": "شماره موبایل و حساب‌های پیام‌رسان خود را برای تأیید هویت در ربات مدیریت ثبت کنید.",
    "auth_group": "مجوزهای مشترک کاربران یک گروه را تعیین کنید. تغییر هر مجوز روی اعضای گروه اثر می‌گذارد.",
    "django_celery_beat_periodictask": "وظایف دوره‌ای مانند پاک‌سازی داده‌های قدیمی را زمان‌بندی یا متوقف کنید.",
    "django_celery_beat_intervalschedule": "فاصلهٔ زمانی اجرای کارهای دوره‌ای را تعیین کنید.",
    "django_celery_beat_crontabschedule": "ساعت و روزهای اجرای کارهای دوره‌ای را تعیین کنید.",
    "django_celery_beat_clockedschedule": "برای یک اجرای مشخص، تاریخ و ساعت انتخاب کنید.",
    "django_celery_beat_solarschedule": "زمان اجرای کار را بر پایهٔ موقعیت خورشید و مکان تنظیم کنید.",
}


class CopyloverAdminSite(UnfoldAdminSite):
    site_header = "مدیریت کپی‌لاور"
    site_title = "کپی‌لاور"
    index_title = "داشبورد مدیریت"
    index_template = "admin/copylover_index.html"
    site_url = None

    def each_context(self, request):
        context = super().each_context(request)
        context["customer_navigation"] = customer_navigation(request)
        name = request.resolver_match.url_name if request.resolver_match else ""
        key = name.rsplit("_", 1)[0] if "_" in name else name
        context["page_help"] = PAGE_HELP.get(key, "از منوی مدیریت به ربات‌ها، کانال‌ها، قوانین کپی و گزارش‌ها دسترسی دارید.")
        return context

    def get_app_list(self, request, app_label=None):
        apps = super().get_app_list(request, app_label)
        if customer_navigation(request):
            for app in apps:
                app["models"] = [model for model in app["models"]
                                 if (app["app_label"], model["object_name"]) in CUSTOMER_MODELS]
            apps = [app for app in apps if app["models"]]
        labels = {
            "bots": "ربات‌ها و کانال‌ها",
            "routing": "قوانین کپی و گزارش‌ها",
            "intelligence": "پالایش محتوا و تأیید خبر",
            "accounts": "حساب‌های کاربری",
            "auth": "گروه‌های دسترسی",
            "django_celery_beat": "زمان‌بندی کارها",
        }
        order = {label: index for index, label in enumerate(labels)}
        for app in apps:
            app["name"] = labels.get(app["app_label"], app["name"])
        return sorted(apps, key=lambda app: order.get(app["app_label"], len(order)))

    def index(self, request, extra_context=None):
        shortcuts = {
            ("bots", "Bot"): ("۱. ربات", "رباتِ دارای اجازهٔ انتشار در مقصد را ثبت کنید.", "ثبت ربات"),
            ("bots", "Channel"): ("۲. مبدأ و مقصد", "کانال خودتان و هر مبدأ عمومی را جداگانه اضافه کنید.", "افزودن کانال"),
            ("routing", "CopyRule"): ("۳. قانون کپی", "برای هر مبدأ، مقصد و فیلترهای کپی را تعیین کنید.", "ساخت قانون"),
            ("routing", "MessageLog"): ("گزارش پیام‌ها", "پیام‌های کپی‌شده، ردشده و خطاها را بررسی کنید.", ""),
            ("intelligence", "ChannelKeyword"): ("کلمات و لینک‌ها", "برای هر مبدأ، عبارت‌های دلخواه را حذف یا جایگزین کنید.", "افزودن عبارت"),
            ("routing", "AdKeyword"): ("فیلتر تبلیغات", "عبارت‌هایی را ثبت کنید که کل پیام را رد می‌کنند.", "افزودن عبارت تبلیغاتی"),
            ("routing", "AdApproval"): ("استثناهای تبلیغ", "متن‌هایی را که برای همین قانون تأیید کرده‌اید مرور کنید.", ""),
            ("routing", "SignaturePattern"): ("امضای پیام", "خط‌های ثابت انتهای پیام را حذف کنید.", "افزودن الگو"),
            ("intelligence", "PendingShare"): ("خبرهای تکراری", "خبرهای مشابه را بررسی کنید.", ""),
            ("accounts", "Account"): ("حساب من", "اطلاعات حساب و پیام‌رسان‌ها را مدیریت کنید.", ""),
        }
        allowed = {(app["app_label"], model["object_name"]): model
                   for app in self.get_app_list(request) for model in app["models"] if model["admin_url"]}
        links = [(title, hint, allowed[key]["admin_url"], add_label, allowed[key].get("add_url"))
                 for key, (title, hint, add_label) in shortcuts.items() if key in allowed]
        stats = []
        daily = []
        chart = {}
        if ("routing", "MessageLog") in allowed:
            from routing.models import MessageLog
            logs = self.get_model_admin(MessageLog).get_queryset(request)
            totals = logs.aggregate(total=Count("pk"), ads=Count("pk", filter=Q(
                status="skipped", review_data__isnull=False)),
                **{status: Count("pk", filter=Q(status=status)) for status in MessageLog.Status.values})
            url = allowed[("routing", "MessageLog")]["admin_url"]
            stats = [("کل پیام‌ها", totals["total"], url)]
            stats.extend((label, totals[value], f"{url}?status__exact={value}")
                         for value, label in MessageLog.Status.choices)
            stats.append(("تبلیغات قابل بازبینی", totals["ads"], url + "?review=ads"))
            first_day = timezone.localdate() - timedelta(days=6)
            chart = {"days": [(first_day + timedelta(days=i)).isoformat() for i in range(7)],
                     "routes": {}, "rows": []}
            start = timezone.make_aware(datetime.combine(first_day, time.min))
            daily = list(logs.filter(created_at__gte=start).annotate(day=TruncDate("created_at"))
                         .values("day", "rule_id", "rule__source__title", "rule__destination__title")
                         .annotate(total=Count("pk"), copied=Count("pk", filter=Q(status="copied")),
                                   skipped=Count("pk", filter=Q(status="skipped")),
                                   failed=Count("pk", filter=Q(status="failed")),
                                   pending=Count("pk", filter=Q(status__in=["pending", "awaiting"])))
                         .order_by("-day", "rule__source__title", "rule__destination__title", "rule_id"))
            for row in daily:
                chart["routes"][row["rule_id"]] = f'{row["rule__source__title"]} ← {row["rule__destination__title"]}'
                chart["rows"].append({"day": (row["day"] - first_day).days, "route": row["rule_id"],
                                      **{key: row[key] for key in ("copied", "skipped", "pending", "failed")}})
                day_start = timezone.make_aware(datetime.combine(row["day"], time.min))
                next_start = timezone.make_aware(datetime.combine(row["day"] + timedelta(days=1), time.min))
                row["url"] = url + "?" + urlencode({
                    "rule__id__exact": row["rule_id"], "created_at__gte": day_start.isoformat(),
                    "created_at__lt": next_start.isoformat(),
                })
        return super().index(request, {"copylover_shortcuts": links, "stats": stats,
                                       "dashboard_js": settings.COPYLOVER_DASHBOARD_JS,
                                       "daily": daily, "chart": chart, **(extra_context or {})})


class CopyloverAdminConfig(AdminConfig):
    default_site = "config.admin.CopyloverAdminSite"
