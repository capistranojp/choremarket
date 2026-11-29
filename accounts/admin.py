from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from . import audit
from .models import AuditEntry, ProviderProfile, User

admin.site.register(User, UserAdmin)


@admin.register(ProviderProfile)
class ProviderProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "city", "approved")
    list_filter = ("approved",)
    actions = ["approve"]

    @admin.action(description="Approve selected providers")
    def approve(self, request, queryset):
        for profile in queryset.select_related("user"):
            audit.log(request.user, "provider.approve", f"Provider {profile.user.username}", "via Django admin")
        queryset.update(approved=True)


@admin.register(AuditEntry)
class AuditEntryAdmin(admin.ModelAdmin):
    list_display = ("created", "actor_name", "action", "target")
    list_filter = ("action",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
