from django.db import models
from django.contrib.auth.models import User
# Create your models here.

class Bus(models.Model):
    bus_name =models.CharField(max_length=100)
    bus_number=models.CharField(max_length=100,unique=True)
    origin=models.CharField(max_length=100)
    destination=models.CharField(max_length=100)
    features=models.TextField()
    start_time=models.TimeField()
    reach_time=models.TimeField()
    no_of_seats=models.PositiveBigIntegerField()
    price=models.DecimalField(max_digits=10,decimal_places=2)

    def __str__(self):
        return f"{self.bus_name} {self.bus_number}  {self.origin}  {self.destination}"


class Seat(models.Model):
    """A physical seat on a bus. Whether it is free depends on the date, so that
    lives on Booking (per Trip), not here."""

    SEAT_TYPE_CHOICES = [
        ('window', 'Window'),
        ('aisle', 'Aisle'),
    ]

    bus = models.ForeignKey(Bus, on_delete=models.CASCADE,related_name='seats')
    seat_number = models.CharField(max_length=10)
    row = models.PositiveIntegerField()
    column = models.PositiveIntegerField()
    seat_type = models.CharField(max_length=10, choices=SEAT_TYPE_CHOICES)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['bus', 'seat_number'], name='unique_seat_number_per_bus'),
        ]

    def __str__(self):
        return f"{self.bus} {self.seat_number}"


class Trip(models.Model):
    """One run of a bus on one date. Every bus runs daily; a Trip row is created
    by the first booking for that date, and its row lock serialises bookings."""

    # CASCADE: deleting a bus removes its empty trips. A trip with bookings is
    # still protected, because Booking.trip is PROTECT.
    bus = models.ForeignKey(Bus, on_delete=models.CASCADE, related_name='trips')
    travel_date = models.DateField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['bus', 'travel_date'], name='one_trip_per_bus_per_day'),
        ]
        ordering = ['travel_date', 'bus_id']

    def __str__(self):
        return f"{self.bus.bus_name} {self.bus.bus_number} on {self.travel_date}"


class Booking(models.Model):
    user=models.ForeignKey(User,on_delete=models.CASCADE)
    # PROTECT: deleting a trip or seat must not silently delete customers' bookings.
    trip=models.ForeignKey(Trip,on_delete=models.PROTECT,related_name='bookings')
    seat=models.ForeignKey(Seat,on_delete=models.PROTECT,related_name='bookings')
    # Fare at the time of booking, so later price changes don't rewrite past tickets.
    price_paid=models.DecimalField(max_digits=10,decimal_places=2)
    booking_time=models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Cancelling deletes the booking row, so a seat has at most one booking per trip.
            # This is what makes double booking impossible, even if the app logic had a bug.
            models.UniqueConstraint(fields=['trip', 'seat'], name='one_booking_per_seat_per_trip'),
        ]

    def __str__(self):
        return f"{self.user.username}-{self.trip}-{self.seat.seat_number}"
