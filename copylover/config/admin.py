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
            ("bots", "Bot"): ("۱. ربات", "رباتِ دارای اجازهٔ انتشار در مقصد را ثبت کنید.", "ثبت ربات"),
            ("bots", "Channel"): ("۲. مبدأ و مقصد", "کانال خودتان و هر مبدأ عمومی را جداگانه اضافه کنید.", "افزودن کانال"),
            ("routing", "CopyRule"): ("۳. قانون کپی", "برای هر مبدأ، مقصد و فیلترهای کپی را تعیین کنید.", "ساخت قانون"),
            ("routing", "MessageLog"): ("گزارش پیام‌ها", "پیام‌های کپی‌شده، ردشده و خطاها را بررسی کنید.", ""),
        }
        allowed = {(app["app_label"], model["object_name"]): model
                   for app in self.get_app_list(request) for model in app["models"] if model["admin_url"]}
        links = [(title, hint, allowed[key]["admin_url"], add_label, allowed[key].get("add_url"))
                 for key, (title, hint, add_label) in shortcuts.items() if key in allowed]
        return super().index(request, {"copylover_shortcuts": links, **(extra_context or {})})


class CopyloverAdminConfig(AdminConfig):
    default_site = "config.admin.CopyloverAdminSite"
