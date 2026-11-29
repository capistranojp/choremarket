import re

from django import forms

from .models import Message

# shortcut: catches phone numbers, emails and web links, not chat handles ("find me on Viber"). Add a word list if people start dodging it.
OFF_PLATFORM = re.compile(
    r"https?://|www\.|[\w.+-]+@[\w-]+\.\w+|\b[\w-]+\.(?:com|net|org|ph|me|io|ly|gl|co)\b|(?:\+?\d[\s().-]?){7,}",
    re.IGNORECASE,
)


class MessageForm(forms.ModelForm):
    class Meta:
        model = Message
        fields = ("body",)
        widgets = {"body": forms.TextInput(attrs={"placeholder": "Write a message", "autocomplete": "off", "maxlength": 1000, "aria-label": "Message"})}
        labels = {"body": ""}

    def clean_body(self):
        body = self.cleaned_data["body"]
        if OFF_PLATFORM.search(body):
            raise forms.ValidationError("For your safety, keep phone numbers, emails and links out of chat. Your contact details are already shared once the job is confirmed.")
        return body
