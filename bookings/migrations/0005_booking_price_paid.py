from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def backfill_price_paid(apps, schema_editor):
    """Existing bookings never stored a price; use the bus's current fare as the best record."""
    Booking = apps.get_model('bookings', 'Booking')
    Bus = apps.get_model('bookings', 'Bus')
    Booking.objects.filter(price_paid__isnull=True).update(
        price_paid=Subquery(Bus.objects.filter(pk=OuterRef('bus_id')).values('price')[:1])
    )


class Migration(migrations.Migration):
    # The NOT NULL change lives in 0006 so PostgreSQL runs it in a separate
    # transaction from this data update (avoids "pending trigger events").

    dependencies = [
        ('bookings', '0004_seat_layout'),
    ]

    operations = [
        migrations.AddField(
            model_name='booking',
            name='price_paid',
            field=models.DecimalField(decimal_places=2, max_digits=10, null=True),
        ),
        migrations.RunPython(backfill_price_paid, migrations.RunPython.noop),
    ]
