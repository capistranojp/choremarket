from django.contrib import admin

from .models import Booking, Dispute, Review

admin.site.register(Booking, list_display=("title", "client", "start", "status"), list_filter=("status",))
admin.site.register(Review)
admin.site.register(Dispute, list_display=("booking", "opened_by", "outcome", "created"))
