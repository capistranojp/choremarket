from django.contrib import admin

from .models import BlockedTerm, Category, Package, Service


admin.site.register(BlockedTerm, list_display=("term", "created"), search_fields=("term",))


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    prepopulated_fields = {"slug": ("name",)}


class PackageInline(admin.TabularInline):
    model = Package
    extra = 1
    max_num = Package.MAX_PER_SERVICE


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ("title", "provider", "category", "active")
    inlines = [PackageInline]
