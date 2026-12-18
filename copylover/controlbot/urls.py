from django.urls import path

from . import views

app_name = "controlbot"
urlpatterns = [path("<str:platform>/<str:secret>/", views.webhook, name="webhook")]
