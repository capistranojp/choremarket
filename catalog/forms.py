from django import forms
from django.forms import BaseInlineFormSet, inlineformset_factory

from . import moderation
from .models import Category, Package, Service

MAX_PHOTO = 2 * 1024 * 1024


class ServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = ("category", "title", "description", "photo", "active")
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = Category.objects.filter(custom=False)  # "Other" is for job posts only

    def clean(self):
        data = super().clean()
        if moderation.prohibited(data.get("title"), data.get("description")):
            raise forms.ValidationError(moderation.REFUSAL)
        return data

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if photo and hasattr(photo, "size") and photo.size > MAX_PHOTO:
            raise forms.ValidationError("Photo must be 2 MB or smaller.")
        return photo


class BasePackageFormSet(BaseInlineFormSet):
    """Removing a package deletes it, unless bookings refer to it: then it is retired (hidden from clients and from the form)."""

    retired_count = 0

    def add_fields(self, form, index):
        super().add_fields(form, index)
        if "DELETE" in form.fields:
            form.fields["DELETE"].label = "Remove this package"

    def delete_existing(self, obj, commit=True):
        if commit and obj.bookings.exists():
            obj.retired = True
            obj.save()
            self.retired_count += 1
        else:
            super().delete_existing(obj, commit)


PackageFormSet = inlineformset_factory(
    Service, Package, formset=BasePackageFormSet, fields=("name", "description", "price", "duration_minutes"),
    extra=Package.MAX_PER_SERVICE, max_num=Package.MAX_PER_SERVICE, validate_max=True, can_delete=True, can_delete_extra=False,
)
