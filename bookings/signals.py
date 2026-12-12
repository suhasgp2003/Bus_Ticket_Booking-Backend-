from django.db.models.signals import post_save
from django.dispatch import receiver
from .models import Bus, Seat

@receiver(post_save, sender=Bus)
def create_seats_for_bus(sender,instance,created,**kwargs):
    if created:
        seats = []
        for i in range(1, instance.no_of_seats + 1):
            column = (i - 1) % 4 + 1
            seats.append(Seat(
                bus=instance,
                seat_number=f"S{i}",
                row=(i - 1) // 4 + 1,
                column=column,
                seat_type='window' if column in (1, 4) else 'aisle',
            ))
        # One INSERT for all seats instead of one per seat.
        Seat.objects.bulk_create(seats)
