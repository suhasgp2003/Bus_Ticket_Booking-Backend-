from django.db import migrations
from django.utils import timezone


def assign_trips(apps, schema_editor):
    """Bookings made before trips existed had no travel date. Treat each one as
    a journey on the (local) day it was booked, which is the best guess we have."""
    Booking = apps.get_model('bookings', 'Booking')
    Trip = apps.get_model('bookings', 'Trip')

    for booking in Booking.objects.filter(trip__isnull=True).iterator():
        trip, _ = Trip.objects.get_or_create(
            bus_id=booking.bus_id,
            travel_date=timezone.localdate(booking.booking_time),
        )
        booking.trip = trip
        booking.save(update_fields=['trip'])


def restore_bus(apps, schema_editor):
    """Reverse: copy the bus back from the trip (Booking.bus exists again here)."""
    Booking = apps.get_model('bookings', 'Booking')
    for booking in Booking.objects.select_related('trip').iterator():
        booking.bus_id = booking.trip.bus_id
        booking.save(update_fields=['bus'])


class Migration(migrations.Migration):
    """Step 2 of 3: give every existing booking a trip."""

    dependencies = [
        ('bookings', '0007_trip'),
    ]

    operations = [
        migrations.RunPython(assign_trips, restore_bus),
    ]
