from django.conf import settings
from django.db import models
from django.db.models import Q


class Message(models.Model):
    booking = models.ForeignKey("bookings.Booking", on_delete=models.CASCADE, related_name="messages", null=True, blank=True)  # empty for a direct message
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+", null=True, blank=True)  # set for direct messages only
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    body = models.TextField(max_length=1000)
    created = models.DateTimeField(auto_now_add=True)
    read = models.BooleanField(default=False)  # read by the recipient, i.e. the other person in the booking

    class Meta:
        ordering = ["created", "id"]

    @classmethod
    def unread_for(cls, user):
        """Messages sent to this user (a chat has two people, so: not sent by them) that they have not opened yet."""
        return cls.objects.filter(read=False).filter(Q(booking__client=user) | Q(booking__provider=user) | Q(recipient=user)).exclude(sender=user)
