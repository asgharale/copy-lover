from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

admin.site.site_header = "کپی‌لاور"
admin.site.site_title = "کپی‌لاور"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("webhooks/control/", include("controlbot.urls")),
    path("webhooks/", include("webhooks.urls")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)