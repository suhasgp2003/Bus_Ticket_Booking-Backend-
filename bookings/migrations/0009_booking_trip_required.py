import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 3 of 3: make the trip required, move the uniqueness rule from
    "one booking per seat" to "one booking per seat per trip", and drop the
    columns that duplicated what trips and bookings now say."""

    dependencies = [
        ('bookings', '0008_assign_existing_bookings_to_trips'),
    ]

    operations = [
        migrations.AlterField(
            model_name='booking',
            name='trip',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name='bookings',
                to='bookings.trip',
            ),
        ),
        migrations.AlterField(
            model_name='booking',
            name='seat',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name='bookings',
                to='bookings.seat',
            ),
        ),
        migrations.RemoveConstraint(
            model_name='booking',
            name='one_booking_per_seat',
        ),
        migrations.AddConstraint(
            model_name='booking',
            constraint=models.UniqueConstraint(fields=('trip', 'seat'), name='one_booking_per_seat_per_trip'),
        ),
        # Booking.bus duplicated Booking.trip.bus; Seat.is_booked duplicated the
        # existence of a Booking row and is meaningless once seats are per-date.
        migrations.RemoveField(
            model_name='booking',
            name='bus',
        ),
        migrations.RemoveField(
            model_name='seat',
            name='is_booked',
        ),
    ]
