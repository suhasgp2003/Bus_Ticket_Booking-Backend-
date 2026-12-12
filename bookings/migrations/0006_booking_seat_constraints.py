from django.db import migrations, models
from django.db.models import Count
import django.db.models.deletion


def check_for_duplicates(apps, schema_editor):
    """Fail with a readable message instead of a raw IntegrityError if old data conflicts."""
    Seat = apps.get_model('bookings', 'Seat')
    Booking = apps.get_model('bookings', 'Booking')
    problems = []
    dup_seats = list(
        Seat.objects.values('bus_id', 'seat_number').annotate(n=Count('id')).filter(n__gt=1)[:10]
    )
    if dup_seats:
        problems.append(f"duplicate seat numbers on the same bus: {dup_seats}")
    dup_bookings = list(
        Booking.objects.values('seat_id').annotate(n=Count('id')).filter(n__gt=1)[:10]
    )
    if dup_bookings:
        problems.append(f"seats with more than one booking: {dup_bookings}")
    if problems:
        raise RuntimeError(
            "Cannot add uniqueness constraints until these rows are fixed in the admin: "
            + "; ".join(problems)
        )


class Migration(migrations.Migration):

    dependencies = [
        ('bookings', '0005_booking_price_paid'),
    ]

    operations = [
        migrations.RunPython(check_for_duplicates, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='booking',
            name='price_paid',
            field=models.DecimalField(decimal_places=2, max_digits=10),
        ),
        migrations.AlterField(
            model_name='booking',
            name='bus',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='bookings.bus'),
        ),
        migrations.AlterField(
            model_name='booking',
            name='seat',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='bookings.seat'),
        ),
        migrations.AddConstraint(
            model_name='seat',
            constraint=models.UniqueConstraint(fields=('bus', 'seat_number'), name='unique_seat_number_per_bus'),
        ),
        migrations.AddConstraint(
            model_name='booking',
            constraint=models.UniqueConstraint(fields=('seat',), name='one_booking_per_seat'),
        ),
    ]
