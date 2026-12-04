import os
import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.db.models import Q
from django.utils import timezone


def avatar_path(instance, filename):
    return f"avatars/{uuid.uuid4().hex}.jpg"  # always re-saved as a small JPEG, so the extension is known


class User(AbstractUser):
    class Role(models.TextChoices):
        CLIENT = "client", "Client"
        PROVIDER = "provider", "Service provider"

    # Admins are Django staff/superusers, so they need no role of their own.
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.CLIENT)
    phone = models.CharField(max_length=20, blank=True)  # masked until a booking is accepted
    avatar = models.ImageField(upload_to=avatar_path, blank=True)  # profile picture, 256 px square
    avatar_approved = models.BooleanField(default=False, editable=False)  # other people see it only after an admin approves it
    terms_accepted_at = models.DateTimeField(null=True, blank=True)  # when they ticked the box agreeing to the Terms and Privacy policy
    birth_date = models.DateField(null=True, blank=True)  # only the age is ever shown; clients must be 13+, providers 18+
    gender = models.CharField(max_length=10, blank=True, choices=[("female", "Female"), ("male", "Male"), ("other", "Other")])
    education = models.CharField(max_length=150, blank=True)
    base_location = models.CharField(max_length=100, blank=True, help_text="Town or city, not an address.")
    emergency_name = models.CharField(max_length=80, blank=True)  # seen only by staff, when this person files a safety report
    emergency_phone = models.CharField(max_length=20, blank=True)
    phone_verified = models.BooleanField(default=False, editable=False)
    email_verified = models.BooleanField(default=False, editable=False)
    # Verification state. The code itself is never stored, only its HMAC.
    phone_code_hash = models.CharField(max_length=64, blank=True, editable=False)
    phone_code_sent = models.DateTimeField(null=True, blank=True, editable=False)
    phone_code_expires = models.DateTimeField(null=True, blank=True, editable=False)
    phone_code_tries = models.PositiveSmallIntegerField(default=0, editable=False)

    class Meta(AbstractUser.Meta):
        constraints = [models.UniqueConstraint(fields=["phone"], condition=Q(phone_verified=True) & ~Q(phone=""), name="unique_verified_phone")]

    @property
    def initials(self):
        """Shown in place of a picture."""
        parts = self.get_full_name().split() or [self.username]
        return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else parts[0][1:2])).upper()

    @property
    def age(self):
        if not self.birth_date:
            return None
        today = timezone.localdate()
        return today.year - self.birth_date.year - ((today.month, today.day) < (self.birth_date.month, self.birth_date.day))

    @property
    def is_provider(self):
        return self.role == self.Role.PROVIDER

    @property
    def reliability(self):
        """Percent of this client's finished bookings that were completed rather than cancelled, or None if no history."""
        done = self.bookings.filter(status="completed").count()
        cancelled = self.bookings.filter(status="cancelled", dispute__isnull=True).count()
        return round(100 * done / (done + cancelled)) if done + cancelled else None


    @property
    def refunded_jobs(self):
        """Jobs this provider was paid nothing for because a dispute ended in a refund (no-shows and bad work)."""
        return self.jobs.filter(dispute__outcome="refund").count()

    @property
    def provider_reliability(self):
        """Percent of this provider's finished jobs that were completed rather than refunded after a dispute, or None if no history."""
        done = self.jobs.filter(status="completed").count()
        failed = self.refunded_jobs
        return round(100 * done / (done + failed)) if done + failed else None


MIN_AGE = {"client": 13, "provider": 18}


def post_path(instance, filename):
    return f"posts/{uuid.uuid4().hex}.jpg"


class ProfilePost(models.Model):
    """The one picture-with-a-caption a person can show on their profile. Anyone who sees it can report it."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile_post")
    image = models.ImageField(upload_to=post_path)
    caption = models.CharField(max_length=300, blank=True)
    created = models.DateTimeField(auto_now=True)


class PostReport(models.Model):
    post = models.ForeignKey(ProfilePost, on_delete=models.CASCADE, related_name="reports")
    reporter = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    reason = models.CharField(max_length=200, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["post", "reporter"], name="one_report_each")]


class Availability(models.Model):
    """One provider, one day: free or not. A day with no row means the provider has not said yet. Booked days are worked out from bookings, not stored."""

    provider = models.ForeignKey(User, on_delete=models.CASCADE, related_name="availability")
    day = models.DateField()
    free = models.BooleanField()
    reason = models.CharField(max_length=200, blank=True)  # required whenever a day that was already set is changed
    from_time = models.TimeField(null=True, blank=True)  # working hours on a free day; empty = the whole day
    to_time = models.TimeField(null=True, blank=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["provider", "day"], name="one_row_per_day")]


class PrivateStorage(FileSystemStorage):
    """Files outside the web-served folders. The folder is read from settings each time, so tests can point it at a temporary one."""

    @property
    def base_location(self):
        return settings.PRIVATE_ROOT

    @property
    def location(self):
        return os.path.abspath(self.base_location)


def id_storage():
    return PrivateStorage()


def id_path(instance, filename):
    return f"provider_ids/{uuid.uuid4().hex}.{filename.rsplit('.', 1)[-1].lower()[:5]}"


class ProviderProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="provider_profile")
    bio = models.TextField(blank=True)
    city = models.CharField(max_length=80, blank=True)
    approved = models.BooleanField(default=False, help_text="Set by an admin after checking the provider's ID.")
    # Approximate service location, rounded to about 1 km on save so a home address is never exposed.
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    # Photo of a government ID, seen only by staff while they decide, then deleted.
    id_photo = models.ImageField(upload_to=id_path, storage=id_storage, blank=True)

    def __str__(self):
        return self.user.get_full_name() or self.user.username


class Throttle(models.Model):
    """Counts events per key inside a time window (failed logins, texts sent...). In the database so every server process shares it."""

    key = models.CharField(max_length=120, unique=True)
    count = models.PositiveIntegerField(default=0)
    reset_at = models.DateTimeField()


class StaffDevice(models.Model):
    """The authenticator-app secret of a staff member. Staff must pass a 6-digit code once per session before using admin pages."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="staff_device")
    # shortcut: the secret is stored as plain text because the HMAC needs it; encrypt it at rest if the database is shared.
    secret = models.CharField(max_length=32, editable=False)
    confirmed = models.BooleanField(default=False)
    last_step = models.BigIntegerField(default=0, editable=False)  # last accepted 30-second step, so a code cannot be used twice


class AuditEntry(models.Model):
    """Append-only record of what staff did: payouts, refunds, approvals, two-factor changes. Rows cannot be edited or removed here."""

    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    actor_name = models.CharField(max_length=150)  # kept as text so the record survives if the account is removed
    action = models.CharField(max_length=40)
    target = models.CharField(max_length=200)
    detail = models.CharField(max_length=500, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created", "-pk"]

    def save(self, *args, **kwargs):
        if self.pk:
            raise PermissionError("Audit entries cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Audit entries cannot be deleted.")
        # shortcut: queryset.delete() and raw SQL can still remove rows; add a database trigger or ship the log elsewhere if that matters.


class SavedProvider(models.Model):
    """A client's shortlist of providers they want to find again."""

    client = models.ForeignKey(User, on_delete=models.CASCADE, related_name="saved_providers")
    provider = models.ForeignKey(User, on_delete=models.CASCADE, related_name="saved_by")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created"]
        constraints = [models.UniqueConstraint(fields=["client", "provider"], name="one_save_each")]
