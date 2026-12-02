import io

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.core.files.base import ContentFile
from PIL import Image, ImageOps

from django.utils import timezone
from django.utils.safestring import mark_safe

from . import phone
from .models import MIN_AGE, ProfilePost, ProviderProfile, User


def square_jpeg(photo, size, *, fit=True):
    """Re-encode an upload as a JPEG: drops EXIF (GPS) and any odd format. Square crop for avatars, shrink-to-fit for posts."""
    img = ImageOps.exif_transpose(Image.open(photo)).convert("RGB")
    img = ImageOps.fit(img, (size, size)) if fit else ImageOps.contain(img, (size, size))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return ContentFile(buf.getvalue())


def clean_number(raw, exclude=None):
    try:
        number = phone.normalize(raw)
    except ValueError as e:
        raise forms.ValidationError(str(e))
    if User.objects.filter(phone=number, phone_verified=True).exclude(pk=getattr(exclude, "pk", None)).exists():
        raise forms.ValidationError("That number is already verified on another account.")
    return number


class SignupForm(UserCreationForm):
    agree = forms.BooleanField(required=True, label=mark_safe('I agree to the <a href="/terms/" target="_blank" rel="noopener">Terms of use</a> and the <a href="/privacy/" target="_blank" rel="noopener">Privacy policy</a>, and I consent to my details being used as they describe.'),
                               error_messages={"required": "Tick the box to agree to the Terms and Privacy policy."})
    birth_date = forms.DateField(label="Date of birth", widget=forms.DateInput(attrs={"type": "date"}), help_text="Clients must be 13 or older, service providers 18 or older. Only your age is shown to others.")

    class Meta:
        model = User
        fields = ("username", "first_name", "last_name", "email", "phone", "birth_date", "role")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["phone"].required = True
        self.fields["email"].required = True
        self.fields["email"].help_text = "Used to reset your password if you forget it."
        self.fields["phone"].help_text = "We text you a code to confirm it. You need a verified number to book or accept jobs."

    def clean_phone(self):
        return clean_number(self.cleaned_data["phone"])

    def clean(self):
        data = super().clean()
        born, role = data.get("birth_date"), data.get("role")
        if born and role in MIN_AGE:
            today = timezone.localdate()
            age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
            if age < MIN_AGE[role] or age > 120:
                self.add_error("birth_date", f"{'Service providers' if role == 'provider' else 'Clients'} must be at least {MIN_AGE[role]} years old." if age < MIN_AGE[role] else "Enter your real date of birth.")
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.terms_accepted_at = timezone.now()
        if commit:
            user.save()
        if commit and user.is_provider:
            ProviderProfile.objects.create(user=user)  # stays unapproved until an admin approves
        return user


class ProfileForm(forms.Form):
    avatar = forms.ImageField(required=False, label="Profile picture", help_text="Other people see it. JPG or PNG, up to 5 MB. We shrink it to a small square.")
    remove_avatar = forms.BooleanField(required=False, label="Remove my picture")
    gender = forms.ChoiceField(required=False, choices=[("", "Prefer not to say")] + User._meta.get_field("gender").choices)
    education = forms.CharField(max_length=150, required=False, help_text="For example: BS Computer Science, Don Bosco College.")
    base_location = forms.CharField(max_length=100, required=False, label="Location base", help_text="Your town or city. Shown on your profile.")
    emergency_name = forms.CharField(max_length=80, required=False, label="Emergency contact name", help_text="Only our team sees this, and only if you send a safety report.")
    emergency_phone = forms.CharField(max_length=20, required=False, label="Emergency contact number")
    email = forms.EmailField(required=False, help_text="Used to reset your password and to email you alerts.")
    phone = forms.CharField(max_length=20, required=False, help_text="Shown to the other person only after a booking is accepted.")
    bio = forms.CharField(max_length=1000, required=False, widget=forms.Textarea(attrs={"rows": 4}))
    city = forms.CharField(max_length=80, required=False)
    latitude = forms.FloatField(required=False, min_value=-90, max_value=90, widget=forms.HiddenInput)
    longitude = forms.FloatField(required=False, min_value=-180, max_value=180, widget=forms.HiddenInput)
    id_consent = forms.BooleanField(required=False, label="I agree that the team can look at my ID photo to check who I am. It is kept private and deleted once they decide.")
    id_photo = forms.ImageField(required=False, label="Photo of a government ID", help_text="Only our team sees it, to check who you are before approving you. It is deleted once we decide. JPG or PNG, up to 5 MB.")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.profile = getattr(user, "provider_profile", None) if user.is_provider else None
        self.initial.update(phone=user.phone, email=user.email, gender=user.gender, education=user.education, base_location=user.base_location, emergency_name=user.emergency_name, emergency_phone=user.emergency_phone)
        if self.profile:
            self.initial.update(bio=self.profile.bio, city=self.profile.city, latitude=self.profile.latitude, longitude=self.profile.longitude)
        else:
            for name in ("bio", "city", "latitude", "longitude", "id_photo", "id_consent"):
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
        if data.get("id_photo") and not data.get("id_consent"):
            self.add_error("id_consent", "Tick the box to agree before uploading your ID.")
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
        for f in ("gender", "education", "base_location", "emergency_name", "emergency_phone"):
            setattr(self.user, f, self.cleaned_data[f])
        self.user.save(update_fields=["gender", "education", "base_location", "emergency_name", "emergency_phone"])
        photo = self.cleaned_data["avatar"]
        if photo or self.cleaned_data["remove_avatar"]:
            self.user.avatar.delete(save=False)
        if photo:
            self.user.avatar.save("avatar.jpg", square_jpeg(photo, 256), save=False)
        if photo or self.cleaned_data["remove_avatar"]:
            self.user.avatar_approved = bool(photo) and self.user.is_staff
            self.user.save(update_fields=["avatar", "avatar_approved"])
        if self.profile:
            self.profile.bio, self.profile.city = self.cleaned_data["bio"], self.cleaned_data["city"]
            lat, lng = self.cleaned_data["latitude"], self.cleaned_data["longitude"]
            self.profile.latitude, self.profile.longitude = (None, None) if lat is None else (round(lat, 2), round(lng, 2))
            if self.cleaned_data["id_photo"]:
                self.profile.id_photo.delete(save=False)  # a new upload replaces the old file
                self.profile.id_photo = self.cleaned_data["id_photo"]
            self.profile.save()


class PostForm(forms.ModelForm):
    class Meta:
        model = ProfilePost
        fields = ("image", "caption")
        widgets = {"caption": forms.TextInput(attrs={"placeholder": "Say something about it"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["image"].required = not self.instance.pk  # editing the caption keeps the old picture

    def clean_image(self):
        photo = self.cleaned_data.get("image")
        if photo and getattr(photo, "size", 0) > 5 * 1024 * 1024:
            raise forms.ValidationError("That photo is over 5 MB.")
        if photo and hasattr(photo, "image") and photo.image.format not in ("JPEG", "PNG"):
            raise forms.ValidationError("Use a JPG or PNG photo.")
        return photo

    def save(self, commit=True):
        post = super().save(commit=False)
        photo = self.cleaned_data.get("image")
        if photo and hasattr(photo, "image"):
            if post.pk:
                ProfilePost.objects.get(pk=post.pk).image.delete(save=False)
            post.image.save("post.jpg", square_jpeg(photo, 1024, fit=False), save=False)
        post.save()
        return post
