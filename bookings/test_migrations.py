"""Checks that bookings made before trips existed survive the 0007-0009 migrations."""
from datetime import date, datetime, timezone as dt_timezone

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE_TRIPS = [("bookings", "0006_booking_seat_constraints")]
AFTER_TRIPS = [("bookings", "0009_booking_trip_required")]


class TripMigrationTests(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()  # pick up the state left by the previous migrate
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        # Leave the schema at the latest migration for the tests that run after this one.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_bookings_get_a_trip_on_the_day_they_were_made(self):
        old_apps = self.migrate(BEFORE_TRIPS)
        Bus = old_apps.get_model("bookings", "Bus")
        Seat = old_apps.get_model("bookings", "Seat")
        Booking = old_apps.get_model("bookings", "Booking")
        User = old_apps.get_model("auth", "User")

        user = User.objects.create(username="early-customer")
        bus = Bus.objects.create(
            bus_name="City Express", bus_number="CE-101", origin="Bengaluru",
            destination="Mysuru", features="AC", start_time="09:00",
            reach_time="12:00", no_of_seats=3, price="250.00",
        )
        # Historical models don't fire the seat-generating signal, so add seats by hand.
        seats = [
            Seat.objects.create(bus=bus, seat_number=f"S{n}", row=1, column=n,
                                seat_type="window", is_booked=True)
            for n in (1, 2, 3)
        ]
        booked_at = [
            datetime(2026, 3, 1, 10, 0, tzinfo=dt_timezone.utc),   # 1 Mar in India
            datetime(2026, 3, 1, 20, 0, tzinfo=dt_timezone.utc),   # already 2 Mar in India
            datetime(2026, 3, 1, 11, 0, tzinfo=dt_timezone.utc),   # 1 Mar again: same trip as the first
        ]
        for seat, when in zip(seats, booked_at):
            booking = Booking.objects.create(user=user, bus=bus, seat=seat, price_paid="250.00")
            Booking.objects.filter(id=booking.id).update(booking_time=when)

        new_apps = self.migrate(AFTER_TRIPS)
        Trip = new_apps.get_model("bookings", "Trip")
        Booking = new_apps.get_model("bookings", "Booking")

        travel_dates = dict(
            Booking.objects.values_list("seat__seat_number", "trip__travel_date")
        )
        self.assertEqual(travel_dates, {
            "S1": date(2026, 3, 1),
            "S2": date(2026, 3, 2),
            "S3": date(2026, 3, 1),
        })
        self.assertEqual(Trip.objects.filter(bus_id=bus.id).count(), 2)
