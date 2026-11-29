import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# Keep in step with Booking.BLOCKING.
BLOCKING = "'pending', 'confirmed', 'in_progress', 'disputed'"


def fill_provider(apps, schema_editor):
    Booking = apps.get_model("bookings", "Booking")
    for b in Booking.objects.select_related("package__service"):
        Booking.objects.filter(pk=b.pk).update(provider_id=b.package.service.provider_id)


def add_overlap_constraint(apps, schema_editor):
    """On PostgreSQL the database itself refuses overlapping bookings for one provider, even when two requests race.
    Other databases (SQLite for development) rely on Booking.clean only."""
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    schema_editor.execute(
        "ALTER TABLE bookings_booking ADD CONSTRAINT booking_no_provider_overlap "
        'EXCLUDE USING gist (provider_id WITH =, tstzrange("start", "end") WITH &&) '
        f"WHERE (status IN ({BLOCKING}))"
    )


def drop_overlap_constraint(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("ALTER TABLE bookings_booking DROP CONSTRAINT booking_no_provider_overlap")


class Migration(migrations.Migration):
    dependencies = [
        ("bookings", "0004_booking_price"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="booking",
            name="provider",
            field=models.ForeignKey(editable=False, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="jobs", to=settings.AUTH_USER_MODEL),
        ),
        migrations.RunPython(fill_provider, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="booking",
            name="provider",
            field=models.ForeignKey(editable=False, on_delete=django.db.models.deletion.PROTECT, related_name="jobs", to=settings.AUTH_USER_MODEL),
        ),
        migrations.RunPython(add_overlap_constraint, drop_overlap_constraint),
    ]
