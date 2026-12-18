from django.urls import path
from . import views

app_name = "webhooks"
urlpatterns = [
    path("<str:platform>/<uuid:secret>/", views.receive, name="receive"),
]