from django.contrib import admin


class OwnerScopedAdmin(admin.ModelAdmin):
    """Non-superusers only see their own rows, and can only pick their own objects in dropdowns."""
    owner_lookup = "owner"      # path from this model to the owning User

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        return qs.filter(**{self.owner_lookup: request.user})

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not request.user.is_superuser and "queryset" not in kwargs:
            lookup = getattr(db_field.related_model, "OWNER_LOOKUP", None)
            if lookup:
                kwargs["queryset"] = db_field.related_model._default_manager.filter(
                    **{lookup: request.user})
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if "owner" in fields and not request.user.is_superuser:
            fields.remove("owner")
        return fields

    def save_model(self, request, obj, form, change):
        if hasattr(obj, "owner_id") and obj.owner_id is None and not request.user.is_superuser:
            obj.owner = request.user
        super().save_model(request, obj, form, change)