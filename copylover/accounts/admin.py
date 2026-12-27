from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import Account, ChatIdentity, User


class ChatIdentityInline(TabularInline):
    model = ChatIdentity
    extra = 0
    max_num = 2
    fields = ("platform", "username", "chat_id", "verified_at")
    readonly_fields = ("verified_at",)


@admin.register(User)
class UserAdmin(DjangoUserAdmin, ModelAdmin):
    fieldsets = DjangoUserAdmin.fieldsets + (("پیام‌رسان‌ها", {"fields": ("phone",)}),)
    add_fieldsets = DjangoUserAdmin.add_fieldsets + (("پیام‌رسان‌ها", {"fields": ("phone",)}),)
    list_display = ("username", "phone", "is_staff", "is_active")
    search_fields = ("username", "phone", "first_name", "last_name")
    inlines = [ChatIdentityInline]


@admin.register(Account)
class MyAccountAdmin(ModelAdmin):
    """Every staff user sees and edits only their own account here."""
    fields = ("username", "first_name", "last_name", "phone")
    inlines = [ChatIdentityInline]

    def get_queryset(self, request):
        return super().get_queryset(request).filter(pk=request.user.pk)

    def get_readonly_fields(self, request, obj=None):
        ro = ["username"]
        if obj and obj.phone and not request.user.is_superuser:
            ro.append("phone")
        return ro

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
