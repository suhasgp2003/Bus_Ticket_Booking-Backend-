import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 1 of 3: add Trip, and a nullable Booking.trip to fill in step 2."""

    dependencies = [
        ('bookings', '0006_booking_seat_constraints'),
    ]

    operations = [
        migrations.CreateModel(
            name='Trip',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('travel_date', models.DateField()),
                ('bus', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='trips', to='bookings.bus')),
            ],
            options={
                'ordering': ['travel_date', 'bus_id'],
                'constraints': [
                    models.UniqueConstraint(fields=('bus', 'travel_date'), name='one_trip_per_bus_per_day'),
                ],
            },
        ),
        migrations.AddField(
            model_name='booking',
            name='trip',
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='bookings',
                to='bookings.trip',
            ),
        ),
    ]
