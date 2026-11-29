from django.contrib import admin

from .models import LedgerEntry

admin.site.register(LedgerEntry, list_display=("user", "kind", "amount", "booking", "created"), list_filter=("kind",))
