from django.contrib import admin

from .models import Notification, PushDevice

admin.site.register(Notification, list_display=("user", "text", "read", "created"))
admin.site.register(PushDevice, list_display=("user", "created"))
