from django.contrib.admin import AdminSite
from django.contrib.admin.apps import AdminConfig


class CopyloverAdminSite(AdminSite):
    site_header = "مدیریت کپی‌لاور"
    site_title = "کپی‌لاور"
    index_title = "داشبورد مدیریت"
    index_template = "admin/copylover_index.html"
    site_url = None

    def get_app_list(self, request, app_label=None):
        apps = super().get_app_list(request, app_label)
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
            ("bots", "Bot"): ("۱. ثبت ربات", "توکن ربات و روش دریافت پیام را تنظیم کنید."),
            ("bots", "Channel"): ("۲. تنظیم کانال", "مبدأ و مقصد را ثبت کنید یا پایش عمومی را آغاز کنید."),
            ("routing", "CopyRule"): ("۳. ساخت قانون کپی", "کانال‌ها را به هم وصل کنید و شرایط کپی را تعیین کنید."),
            ("routing", "MessageLog"): ("گزارش پیام‌ها", "پیام‌های کپی‌شده، ردشده و خطاها را بررسی کنید."),
        }
        allowed = {(app["app_label"], model["object_name"]): model["admin_url"]
                   for app in self.get_app_list(request) for model in app["models"] if model["admin_url"]}
        links = [(title, hint, allowed[key]) for key, (title, hint) in shortcuts.items() if key in allowed]
        return super().index(request, {"copylover_shortcuts": links, **(extra_context or {})})


class CopyloverAdminConfig(AdminConfig):
    default_site = "config.admin.CopyloverAdminSite"
