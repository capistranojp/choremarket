from django import forms
from django.utils import timezone

from catalog import moderation
from catalog.models import Category

from .models import Booking, ClientReview, Dispute, JobPhoto, JobPost, Review, SafetyReport


class BookingForm(forms.ModelForm):
    start = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}), label="Date and time")

    class Meta:
        model = Booking
        fields = ("start", "address", "notes")
        widgets = {"notes": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, package, client, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.package, self.instance.client = package, client


class ReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ("rating", "comment")
        widgets = {"rating": forms.NumberInput(attrs={"min": 1, "max": 5})}


class ClientReviewForm(ReviewForm):
    class Meta(ReviewForm.Meta):
        model = ClientReview


class DisputeForm(forms.ModelForm):
    class Meta:
        model = Dispute
        fields = ("reason",)
        widgets = {"reason": forms.Textarea(attrs={"rows": 5})}
        labels = {"reason": "What went wrong?"}


class DisputeResponseForm(forms.ModelForm):
    class Meta:
        model = Dispute
        fields = ("response",)
        widgets = {"response": forms.Textarea(attrs={"rows": 5})}
        labels = {"response": "Your side of the story"}

    def clean_response(self):
        text = self.cleaned_data["response"].strip()
        if not text:
            raise forms.ValidationError("Write what happened from your side.")
        return text


class JobPostForm(forms.ModelForm):
    start = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}), label="Date and time")
    latitude = forms.FloatField(min_value=-90, max_value=90, widget=forms.HiddenInput)
    longitude = forms.FloatField(min_value=-180, max_value=180, widget=forms.HiddenInput)

    class Meta:
        model = JobPost
        fields = ("category", "title", "description", "start", "duration_minutes", "budget", "address", "latitude", "longitude")
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}
        labels = {"budget": "Your budget (₱)", "duration_minutes": "How long will it take (minutes)?"}

    flagged = False  # set when the word list caught the text, so the view can log the attempt

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = Category.objects.order_by("custom", "name")  # "Other" last
        self.fields["category"].help_text = "Pick Other for anything that doesn't fit. Other requests are checked by our team before providers see them."

    def clean(self):
        data = super().clean()
        category, description = data.get("category"), data.get("description", "")
        if moderation.prohibited(data.get("title"), description):
            self.flagged = True
            raise forms.ValidationError(moderation.REFUSAL)
        if category and category.custom and len(description.strip()) < 30:
            self.add_error("description", "For Other requests, describe the job in at least 30 characters so our team can check it.")
        return data

    def clean_start(self):
        start = self.cleaned_data["start"]
        if start <= timezone.now():
            raise forms.ValidationError("Pick a time in the future.")
        return start

    def clean_latitude(self):
        return round(self.cleaned_data["latitude"], 2)

    def clean_longitude(self):
        return round(self.cleaned_data["longitude"], 2)


class PhotoForm(forms.ModelForm):
    class Meta:
        model = JobPhoto
        fields = ("kind", "image")

    def clean_image(self):
        image = self.cleaned_data["image"]
        if image.size > 5 * 1024 * 1024:
            raise forms.ValidationError("Photo must be 5 MB or smaller.")
        return image


class SafetyForm(forms.ModelForm):
    class Meta:
        model = SafetyReport
        fields = ("category", "note")
        widgets = {"category": forms.RadioSelect, "note": forms.Textarea(attrs={"rows": 3})}
        labels = {"category": "What is happening?", "note": "Anything else we should know? (optional)"}
