from django.conf import settings
from django.db import models


class Category(models.Model):
    name = models.CharField(max_length=60, unique=True)
    slug = models.SlugField(unique=True)
    icon = models.CharField(max_length=40, blank=True, help_text="Lucide icon name, e.g. shirt")
    # The "Other" category: for custom job posts only. Its posts are held for staff review before providers can see them.
    custom = models.BooleanField(default=False)

    class Meta:
        verbose_name_plural = "categories"
        ordering = ["custom", "name"]

    def __str__(self):
        return self.name


class BlockedTerm(models.Model):
    """Extra words or phrases staff add in the admin. Requests and listings containing one are refused, like the built-in list in moderation.py."""

    term = models.CharField(max_length=60, unique=True)
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        self.term = " ".join(self.term.lower().split())
        super().save(*args, **kwargs)

    def __str__(self):
        return self.term


class Service(models.Model):
    provider = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="services")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="services")
    title = models.CharField(max_length=120)
    description = models.TextField()
    photo = models.ImageField(upload_to="services/", blank=True)
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title

    @property
    def listed(self):
        return self.active and self.provider.provider_profile.approved


class Package(models.Model):
    MAX_PER_SERVICE = 3

    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="packages")
    name = models.CharField(max_length=60)
    description = models.CharField(max_length=200, blank=True)
    price = models.DecimalField(max_digits=8, decimal_places=2)
    duration_minutes = models.PositiveIntegerField(default=60)
    retired = models.BooleanField(default=False, help_text="Removed by the provider but kept because bookings refer to it.")

    class Meta:
        ordering = ["price"]

    def __str__(self):
        return f"{self.service.title} · {self.name}"

    def clean(self):
        from django.core.exceptions import ValidationError

        if not self.service_id:
            return
        others = Package.objects.filter(service=self.service, retired=False).exclude(pk=self.pk)
        if others.count() >= self.MAX_PER_SERVICE:
            raise ValidationError("A service can have at most 3 packages.")
