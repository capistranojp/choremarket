import io

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.core.files.base import ContentFile
from PIL import Image, ImageOps

from . import phone
from .models import ProviderProfile, User


def clean_number(raw, exclude=None):
    try:
        number = phone.normalize(raw)
    except ValueError as e:
        raise forms.ValidationError(str(e))
    if User.objects.filter(phone=number, phone_verified=True).exclude(pk=getattr(exclude, "pk", None)).exists():
        raise forms.ValidationError("That number is already verified on another account.")
    return number


class SignupForm(UserCreationForm):
    class Meta:
        model = User
        fields = ("username", "first_name", "last_name", "email", "phone", "role")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["phone"].required = True
        self.fields["email"].required = True
        self.fields["email"].help_text = "Used to reset your password if you forget it."
        self.fields["phone"].help_text = "We text you a code to confirm it. You need a verified number to book or accept jobs."

    def clean_phone(self):
        return clean_number(self.cleaned_data["phone"])

    def save(self, commit=True):
        user = super().save(commit)
        if commit and user.is_provider:
            ProviderProfile.objects.create(user=user)  # stays unapproved until an admin approves
        return user


class ProfileForm(forms.Form):
    avatar = forms.ImageField(required=False, label="Profile picture", help_text="Other people see it. JPG or PNG, up to 5 MB. We shrink it to a small square.")
    remove_avatar = forms.BooleanField(required=False, label="Remove my picture")
    email = forms.EmailField(required=False, help_text="Used to reset your password and to email you alerts.")
    phone = forms.CharField(max_length=20, required=False, help_text="Shown to the other person only after a booking is accepted.")
    bio = forms.CharField(max_length=1000, required=False, widget=forms.Textarea(attrs={"rows": 4}))
    city = forms.CharField(max_length=80, required=False)
    latitude = forms.FloatField(required=False, min_value=-90, max_value=90, widget=forms.HiddenInput)
    longitude = forms.FloatField(required=False, min_value=-180, max_value=180, widget=forms.HiddenInput)
    id_photo = forms.ImageField(required=False, label="Photo of a government ID", help_text="Only our team sees it, to check who you are before approving you. It is deleted once we decide. JPG or PNG, up to 5 MB.")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.profile = getattr(user, "provider_profile", None) if user.is_provider else None
        self.initial["phone"], self.initial["email"] = user.phone, user.email
        if self.profile:
            self.initial.update(bio=self.profile.bio, city=self.profile.city, latitude=self.profile.latitude, longitude=self.profile.longitude)
        else:
            for name in ("bio", "city", "latitude", "longitude", "id_photo"):
                del self.fields[name]

    def clean_phone(self):
        return clean_number(self.cleaned_data["phone"], self.user) if self.cleaned_data["phone"] else ""

    def clean_avatar(self):
        photo = self.cleaned_data["avatar"]
        if photo and photo.size > 5 * 1024 * 1024:
            raise forms.ValidationError("That photo is over 5 MB.")
        if photo and photo.image.format not in ("JPEG", "PNG"):
            raise forms.ValidationError("Use a JPG or PNG photo.")
        return photo

    def clean_id_photo(self):
        photo = self.cleaned_data["id_photo"]
        if photo and photo.size > 5 * 1024 * 1024:
            raise forms.ValidationError("That photo is over 5 MB.")
        return photo

    def clean(self):
        data = super().clean()
        if (data.get("latitude") is None) != (data.get("longitude") is None):
            raise forms.ValidationError("Pick a point on the map, not just half of one.")
        return data

    def save(self):
        if self.cleaned_data["email"] != self.user.email:
            self.user.email, self.user.email_verified = self.cleaned_data["email"], False  # a new address has to be confirmed again
            self.user.save(update_fields=["email", "email_verified"])
        if self.cleaned_data["phone"] != self.user.phone:  # a new number has to be verified again
            self.user.phone, self.user.phone_verified, self.user.phone_code_hash = self.cleaned_data["phone"], False, ""
            self.user.save(update_fields=["phone", "phone_verified", "phone_code_hash"])
        photo = self.cleaned_data["avatar"]
        if photo or self.cleaned_data["remove_avatar"]:
            self.user.avatar.delete(save=False)
        if photo:
            img = ImageOps.fit(ImageOps.exif_transpose(Image.open(photo)).convert("RGB"), (256, 256))  # square, and re-encoding drops the photo's GPS tags
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=85)
            self.user.avatar.save("avatar.jpg", ContentFile(buf.getvalue()), save=False)
        if photo or self.cleaned_data["remove_avatar"]:
            self.user.save(update_fields=["avatar"])
        if self.profile:
            self.profile.bio, self.profile.city = self.cleaned_data["bio"], self.cleaned_data["city"]
            lat, lng = self.cleaned_data["latitude"], self.cleaned_data["longitude"]
            self.profile.latitude, self.profile.longitude = (None, None) if lat is None else (round(lat, 2), round(lng, 2))
            if self.cleaned_data["id_photo"]:
                self.profile.id_photo.delete(save=False)  # a new upload replaces the old file
                self.profile.id_photo = self.cleaned_data["id_photo"]
            self.profile.save()
