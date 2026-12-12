from django.contrib import admin
from .models import Bus, Seat, Trip, Booking

# Register your models here.

class BusAdmin(admin.ModelAdmin):
    list_display = ('bus_name', 'bus_number', 'origin', 'destination', 'start_time')

class SeatAdmin(admin.ModelAdmin):
    list_display = ('seat_number', 'bus', 'seat_type')
    list_filter = ('bus',)

class TripAdmin(admin.ModelAdmin):
    list_display = ('bus', 'travel_date', 'booked_seats')
    list_filter = ('travel_date', 'bus')
    date_hierarchy = 'travel_date'

    @admin.display(description='Booked seats')
    def booked_seats(self, trip):
        return trip.bookings.count()

class BookingAdmin(admin.ModelAdmin):
    list_display = ('user', 'trip', 'seat', 'price_paid', 'booking_time')
    list_filter = ('trip__travel_date',)
    list_select_related = ('user', 'trip__bus', 'seat__bus')

admin.site.register(Bus, BusAdmin)
admin.site.register(Seat, SeatAdmin)
admin.site.register(Trip, TripAdmin)
admin.site.register(Booking, BookingAdmin)
