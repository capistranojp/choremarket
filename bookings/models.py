import secrets
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from catalog.models import Category, Package
from payments.fees import fee_for


class Booking(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETED = "completed", "Completed"
        DECLINED = "declined", "Declined"
        EXPIRED = "expired", "Expired"
        DISPUTED = "disputed", "Disputed"
        CANCELLED = "cancelled", "Cancelled"

    # Statuses that hold the provider's time slot.
    BLOCKING = (Status.PENDING, Status.CONFIRMED, Status.IN_PROGRESS, Status.DISPUTED)
    # Statuses after which the client's address and phone are shown to the provider.
    UNMASKED = (Status.CONFIRMED, Status.IN_PROGRESS, Status.COMPLETED, Status.DISPUTED)

    client = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bookings")
    package = models.ForeignKey(Package, on_delete=models.PROTECT, related_name="bookings", null=True, blank=True)  # empty for jobs that came from a job post
    # Copied from the package's service on creation. Kept on this table so PostgreSQL can enforce "no overlapping bookings per provider".
    provider = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="jobs", editable=False)
    start = models.DateTimeField()
    end = models.DateTimeField(editable=False)
    price = models.DecimalField(max_digits=8, decimal_places=2, editable=False, default=0)  # snapshot, so later package edits cannot change what was held
    title = models.CharField(max_length=120, editable=False, default="")  # snapshot of the service (or job post) title
    minutes = models.PositiveIntegerField(editable=False, default=0)  # snapshot of the duration
    # One-time job code. The client sees it once the provider accepts; the provider types it in after the work is done.
    code = models.CharField(max_length=6, blank=True, editable=False)
    code_attempts = models.PositiveSmallIntegerField(default=0, editable=False)
    address = models.CharField(max_length=255)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    decline_reason = models.CharField(max_length=200, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start"]

    @property
    def missing_photos(self):
        """Photo kinds the provider still has to upload before the job can be finished."""
        have = set(self.photos.filter(uploaded_by_id=self.provider_id).values_list("kind", flat=True))
        return [k for k in ("before", "after", "evidence") if k not in have]

    @property
    def reference(self):
        """Receipt number: unique because it ends in the booking's own id."""
        return f"EH-{timezone.localtime(self.created):%Y%m%d}-{self.pk:06d}"

    # Chat opens once the provider accepts, stays writable while the job runs, and is read-only afterwards.
    # Either party can open a dispute only while the job has not been paid out.
    DISPUTABLE = (Status.CONFIRMED, Status.IN_PROGRESS)
    CHAT_OPEN = DISPUTABLE + (Status.DISPUTED,)  # chat stays open during a dispute so both sides can give their account
    CHAT_VISIBLE = CHAT_OPEN + (Status.COMPLETED,)

    @property
    def chat_visible(self):
        return self.status in self.CHAT_VISIBLE

    @property
    def provider_gets(self):
        """What the provider keeps of the price after the platform fee."""
        return self.price - fee_for(self.price)

    @property
    def details_visible(self):
        return self.status in self.UNMASKED

    # After the scheduled end, a job whose code was never entered (and that nobody disputed) blocks both people this long.
    CODE_GRACE = timedelta(hours=12)
    MAX_CODE_ATTEMPTS = 5

    # Cancelling a confirmed job this close to its start pays the provider a share of the price, for the time they kept free.
    FEE_WINDOW = timedelta(hours=24)
    FEE_RATE = Decimal("0.20")

    def cancel_fee(self):
        """What the client would pay to cancel right now: nothing for a request nobody accepted yet or with plenty of notice."""
        if self.status != self.Status.CONFIRMED or self.start - timezone.now() >= self.FEE_WINDOW:
            return Decimal("0")
        return (self.price * self.FEE_RATE).quantize(Decimal("0.01"))

    @classmethod
    def overdue_for(cls, user):
        """The job that currently blocks this user from accepting or creating jobs, or None."""
        return cls.objects.filter(Q(client=user) | Q(provider=user), status__in=cls.DISPUTABLE, end__lt=timezone.now() - cls.CODE_GRACE).order_by("end").first()

    @staticmethod
    def new_code():
        return f"{secrets.randbelow(10**6):06d}"

    def _from_package(self):
        self.provider = self.package.service.provider
        self.title = self.package.service.title
        self.minutes = self.package.duration_minutes
        self.price = self.package.price

    def clean(self):
        if not self.start:
            return
        if not self.pk and self.package_id:
            self._from_package()
        self.end = self.start + timedelta(minutes=self.minutes)
        clash = Booking.objects.filter(
            provider=self.provider,
            status__in=self.BLOCKING,
            start__lt=self.end,
            end__gt=self.start,
        ).exclude(pk=self.pk)
        if clash.exists():
            raise ValidationError("The provider is already booked at that time. Please pick another slot.")
        if not self.pk:
            s, e = timezone.localtime(self.start), timezone.localtime(self.end)
            row = self.provider.availability.filter(day=s.date()).first()
            if row and not row.free:
                raise ValidationError("The provider marked that day as not available. Check their calendar for a free day.")
            if row and row.from_time and row.to_time and (s.time() < row.from_time or e.date() != s.date() or e.time() > row.to_time):
                raise ValidationError(f"The provider is only free {row.from_time:%-I:%M %p} to {row.to_time:%-I:%M %p} that day. Pick a time inside those hours.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class Review(models.Model):
    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name="review")
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)

    def clean(self):
        if self.booking.status != Booking.Status.COMPLETED:
            raise ValidationError("Only completed bookings can be reviewed.")


class ClientReview(models.Model):
    """The provider's rating of the client after a completed job. The client's rating of the provider is Review."""

    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name="client_review")
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)

    def clean(self):
        if self.booking.status != Booking.Status.COMPLETED:
            raise ValidationError("Only completed bookings can be reviewed.")


class Dispute(models.Model):
    """While a dispute is open the held payment stays frozen: no cancel, complete or payout action applies to a disputed booking."""

    class Outcome(models.TextChoices):
        REFUND = "refund", "Refund the client"
        PAY = "pay", "Pay the provider"
        SPLIT = "split", "Split the payment"

    booking = models.OneToOneField(Booking, on_delete=models.PROTECT, related_name="dispute")
    opened_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reason = models.TextField(max_length=1000)
    created = models.DateTimeField(auto_now_add=True)
    outcome = models.CharField(max_length=8, choices=Outcome.choices, blank=True)
    provider_share = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)  # only for a split: what the provider was awarded before the platform fee
    response = models.TextField(max_length=1000, blank=True)  # the other person's side of the story, added once
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    resolved_at = models.DateTimeField(null=True, blank=True)


class JobPost(models.Model):
    """A client's request for work. The first approved provider nearby who accepts gets the job at the client's budget."""

    class Status(models.TextChoices):
        REVIEW = "review", "Waiting for review"  # "Other" posts: staff check them before providers see them
        OPEN = "open", "Open"
        BOOKED = "booked", "Booked"

    RADIUS_KM = 25

    client = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="job_posts")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="job_posts")
    title = models.CharField(max_length=120)
    description = models.TextField(max_length=1000)
    start = models.DateTimeField()
    duration_minutes = models.PositiveIntegerField(default=60, validators=[MinValueValidator(15), MaxValueValidator(720)])
    budget = models.DecimalField(max_digits=8, decimal_places=2, validators=[MinValueValidator(1)])
    address = models.CharField(max_length=255, help_text="Shown to the provider only after they accept.")
    # Approximate pin, rounded to about 1 km like a provider's, so the exact address stays private until the job is booked.
    latitude = models.FloatField()
    longitude = models.FloatField()
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    MAX_IN_REVIEW = 3  # per client, so one person cannot flood the review queue
    booking = models.OneToOneField(Booking, null=True, blank=True, on_delete=models.PROTECT, related_name="post")
    created = models.DateTimeField(auto_now_add=True)

    @property
    def provider_gets(self):
        return self.budget - fee_for(self.budget)

    class Meta:
        ordering = ["start"]


def private_storage():
    return FileSystemStorage(location=settings.PRIVATE_ROOT)


def photo_path(instance, filename):
    return f"job_photos/{uuid.uuid4().hex}.{filename.rsplit('.', 1)[-1].lower()[:5]}"  # random name, so a leaked URL cannot be guessed


class JobPhoto(models.Model):
    """Before/after evidence. Either side can add photos while the job is open; staff see them in a dispute."""

    class Kind(models.TextChoices):
        BEFORE = "before", "Before"
        AFTER = "after", "After"
        EVIDENCE = "evidence", "Evidence"

    MAX_PER_BOOKING = 8

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="photos")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    image = models.ImageField(upload_to=photo_path, storage=private_storage)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created"]


class SafetyReport(models.Model):
    """'I don't feel safe' from either person on a job. It alerts staff at once and does not tell the other person."""

    class Category(models.TextChoices):
        UNSAFE = "unsafe", "I feel unsafe right now"
        HARASSMENT = "harassment", "Harassment or inappropriate behaviour"
        OTHER = "other", "Something else that worries me"

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="safety_reports")
    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    category = models.CharField(max_length=12, choices=Category.choices)
    note = models.TextField(max_length=500, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created"]
