"""API tests for permissions, validation, booking rules, data integrity and query counts.

Run with:  python manage.py test --settings=TransportNetwork.test_settings
PostgreSQL (also runs the concurrent-booking test):
           python manage.py test --settings=TransportNetwork.test_settings_postgres
"""
import threading
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Booking, Bus, Seat, Trip

# Never send real email from these tests, whatever backend .env configures.
LOCMEM_MAIL = override_settings(
    MAILERS={"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}
)
PASSWORD = "Xy!83jdkq-strong"


def days_from_today(days):
    """A local date `days` from today, as the YYYY-MM-DD string the API takes."""
    return (timezone.localdate() + timedelta(days=days)).isoformat()


TOMORROW = days_from_today(1)


def make_bus(number="CE-101", seats=4, price="250.00", start_time="09:00"):
    """Create a bus through the ORM; the post_save signal generates its seats."""
    return Bus.objects.create(
        bus_name="City Express", bus_number=number, origin="Bengaluru",
        destination="Mysuru", features="AC", start_time=start_time,
        reach_time="12:00", no_of_seats=seats, price=price,
    )


def bus_payload(**overrides):
    payload = {
        "bus_name": "Night Rider", "bus_number": "NR-1", "origin": "Pune",
        "destination": "Goa", "features": "Sleeper", "start_time": "21:00",
        "reach_time": "06:00", "no_of_seats": 8, "price": "900.00",
    }
    payload.update(overrides)
    return payload


@LOCMEM_MAIL
class APITestBase(TestCase):
    def setUp(self):
        cache.clear()  # throttle counters live in the cache
        self.anon = APIClient()
        self.user = User.objects.create_user("sam", "sam@example.com", PASSWORD)
        self.client_user = APIClient()
        self.client_user.force_authenticate(self.user)
        self.staff = User.objects.create_user("boss", "boss@example.com", PASSWORD, is_staff=True)
        self.client_staff = APIClient()
        self.client_staff.force_authenticate(self.staff)

    def seat_ids(self, bus, count):
        return list(Seat.objects.filter(bus=bus).order_by("id").values_list("id", flat=True)[:count])

    def book(self, seats, travel_date=TOMORROW, client=None):
        return (client or self.client_user).post(
            "/api/booking/", {"seats": seats, "travel_date": travel_date}, format="json"
        )

    def seat_map(self, bus, travel_date):
        response = self.anon.get(f"/api/buses/{bus.id}/", {"date": travel_date})
        self.assertEqual(response.status_code, 200)
        return {seat["seat_number"]: seat["is_booked"] for seat in response.data["seats"]}


class BusPermissionTests(APITestBase):
    def test_anyone_can_list_and_view_buses(self):
        bus = make_bus()
        response = self.anon.get("/api/buses/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]["available_seats"], 4)
        self.assertEqual(response.data[0]["travel_date"], timezone.localdate().isoformat())

        response = self.anon.get(f"/api/buses/{bus.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["seats"]), 4)

    def test_anonymous_cannot_create_update_or_delete(self):
        bus = make_bus()
        self.assertEqual(self.anon.post("/api/buses/", bus_payload(), format="json").status_code, 401)
        self.assertEqual(self.anon.patch(f"/api/buses/{bus.id}/", {"price": "0.01"}, format="json").status_code, 401)
        self.assertEqual(self.anon.delete(f"/api/buses/{bus.id}/").status_code, 401)
        bus.refresh_from_db()
        self.assertEqual(str(bus.price), "250.00")
        self.assertEqual(Bus.objects.count(), 1)

    def test_regular_user_cannot_change_buses(self):
        bus = make_bus()
        self.assertEqual(self.client_user.post("/api/buses/", bus_payload(), format="json").status_code, 403)
        self.assertEqual(self.client_user.delete(f"/api/buses/{bus.id}/").status_code, 403)

    def test_staff_can_create_bus_and_seats_are_generated(self):
        response = self.client_staff.post("/api/buses/", bus_payload(no_of_seats=40), format="json")
        self.assertEqual(response.status_code, 201)
        seats = Seat.objects.filter(bus__bus_number="NR-1")
        self.assertEqual(seats.count(), 40)
        self.assertEqual(seats.values("seat_number").distinct().count(), 40)

    def test_seat_count_cannot_change_after_creation(self):
        bus = make_bus(seats=4)
        response = self.client_staff.patch(f"/api/buses/{bus.id}/", {"no_of_seats": 40}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("no_of_seats", response.data)
        # Other edits still work when no_of_seats is unchanged.
        response = self.client_staff.patch(
            f"/api/buses/{bus.id}/", {"price": "300.00", "no_of_seats": 4}, format="json"
        )
        self.assertEqual(response.status_code, 200)

    def test_bus_with_bookings_cannot_be_deleted(self):
        bus = make_bus()
        self.book(self.seat_ids(bus, 1))
        response = self.client_staff.delete(f"/api/buses/{bus.id}/")
        self.assertEqual(response.status_code, 409)
        self.assertTrue(Bus.objects.filter(id=bus.id).exists())
        self.assertEqual(Booking.objects.filter(trip__bus=bus).count(), 1)

    def test_bus_without_bookings_can_be_deleted(self):
        bus = make_bus()
        self.assertEqual(self.client_staff.delete(f"/api/buses/{bus.id}/").status_code, 204)
        self.assertFalse(Seat.objects.filter(bus_id=bus.id).exists())

    def test_bus_whose_bookings_were_cancelled_can_be_deleted(self):
        bus = make_bus()
        booking_id = self.book(self.seat_ids(bus, 1)).data[0]["id"]
        self.client_user.delete("/api/booking/cancel/", {"bookings": [booking_id]}, format="json")
        # The empty trip left behind must not block deletion.
        self.assertEqual(self.client_staff.delete(f"/api/buses/{bus.id}/").status_code, 204)
        self.assertFalse(Trip.objects.filter(bus_id=bus.id).exists())


class RegistrationTests(APITestBase):
    def register(self, **data):
        body = {"username": "newuser", "email": "new@example.com", "password": PASSWORD}
        body.update(data)
        return self.anon.post("/api/register/", {k: v for k, v in body.items() if v is not None}, format="json")

    def test_valid_registration_returns_token_and_user_id(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username="newuser")
        self.assertEqual(response.data["user_id"], user.id)
        self.assertTrue(response.data["token"])
        self.assertTrue(user.check_password(PASSWORD))

    def test_email_is_required(self):
        response = self.register(email=None)
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)

    def test_weak_password_is_rejected(self):
        response = self.register(password="1")
        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.data)
        self.assertFalse(User.objects.filter(username="newuser").exists())

    def test_duplicate_email_is_rejected_case_insensitively(self):
        response = self.register(email="SAM@example.com")
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)

    def test_duplicate_username_is_rejected(self):
        response = self.register(username="sam")
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.data)


class LoginTests(APITestBase):
    def login(self, password=PASSWORD):
        return self.anon.post("/api/login/", {"username": "sam", "password": password}, format="json")

    def test_valid_login_returns_token_and_user_id(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["user_id"], self.user.id)
        self.assertTrue(response.data["token"])

    def test_wrong_password_returns_401(self):
        self.assertEqual(self.login("wrong").status_code, 401)

    def test_login_is_throttled(self):
        allowed = int(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["auth"].split("/")[0])
        for _ in range(allowed):
            self.assertEqual(self.login("wrong").status_code, 401)
        self.assertEqual(self.login().status_code, 429)  # even the right password is blocked


class BookingTests(APITestBase):
    def setUp(self):
        super().setUp()
        self.bus = make_bus()

    def test_booking_requires_login(self):
        response = self.book(self.seat_ids(self.bus, 1), client=self.anon)
        self.assertEqual(response.status_code, 401)

    def test_booking_creates_trip_and_stores_price(self):
        ids = self.seat_ids(self.bus, 2)
        response = self.book(ids)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data), 2)
        self.assertEqual({b["travel_date"] for b in response.data}, {TOMORROW})
        trip = Trip.objects.get()
        self.assertEqual((trip.bus, trip.travel_date.isoformat()), (self.bus, TOMORROW))
        self.assertEqual(
            set(Booking.objects.filter(user=self.user, trip=trip).values_list("price_paid", flat=True)),
            {Decimal("250.00")},
        )

    def test_second_booking_on_same_date_reuses_the_trip(self):
        first, second = self.seat_ids(self.bus, 2)
        self.book([first])
        self.book([second])
        self.assertEqual(Trip.objects.count(), 1)
        self.assertEqual(Booking.objects.count(), 2)

    def test_already_booked_seat_is_rejected_without_changes(self):
        first = self.seat_ids(self.bus, 1)
        self.book(first, client=self.client_staff)
        response = self.book(self.seat_ids(self.bus, 2))  # includes the taken seat
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["seats"], ["S1"])
        self.assertFalse(Booking.objects.filter(user=self.user).exists())

    def test_same_seat_can_be_booked_on_different_dates(self):
        seat = self.seat_ids(self.bus, 1)
        self.assertEqual(self.book(seat, travel_date=days_from_today(1)).status_code, 201)
        self.assertEqual(self.book(seat, travel_date=days_from_today(2), client=self.client_staff).status_code, 201)
        self.assertEqual(Trip.objects.filter(bus=self.bus).count(), 2)

    def test_seat_map_shows_availability_for_the_requested_date(self):
        self.book(self.seat_ids(self.bus, 1), travel_date=days_from_today(1))
        self.assertTrue(self.seat_map(self.bus, days_from_today(1))["S1"])
        self.assertFalse(self.seat_map(self.bus, days_from_today(2))["S1"])

    def test_bus_list_counts_free_seats_for_the_requested_date(self):
        make_bus(number="EMPTY")
        self.book(self.seat_ids(self.bus, 3), travel_date=days_from_today(1))

        def free_seats(travel_date):
            response = self.anon.get("/api/buses/", {"date": travel_date})
            return {bus["bus_number"]: bus["available_seats"] for bus in response.data}

        self.assertEqual(free_seats(days_from_today(1)), {"CE-101": 1, "EMPTY": 4})
        self.assertEqual(free_seats(days_from_today(2)), {"CE-101": 4, "EMPTY": 4})

    def test_bad_date_query_parameter_returns_400(self):
        self.assertEqual(self.anon.get("/api/buses/", {"date": "tomorrow"}).status_code, 400)
        self.assertEqual(self.anon.get(f"/api/buses/{self.bus.id}/", {"date": "2026-13-01"}).status_code, 400)

    def test_travel_date_is_required_and_validated(self):
        seat = self.seat_ids(self.bus, 1)
        cases = {
            "missing": None,
            "not a date": "tomorrow",
            "impossible date": "2026-13-01",
            "in the past": days_from_today(-1),
            "beyond the booking window": days_from_today(settings.BOOKING_WINDOW_DAYS + 1),
        }
        for label, travel_date in cases.items():
            with self.subTest(label):
                body = {"seats": seat} if travel_date is None else {"seats": seat, "travel_date": travel_date}
                response = self.client_user.post("/api/booking/", body, format="json")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.data)
        self.assertFalse(Booking.objects.exists())

    def test_last_day_of_the_booking_window_is_allowed(self):
        response = self.book(self.seat_ids(self.bus, 1), travel_date=days_from_today(settings.BOOKING_WINDOW_DAYS))
        self.assertEqual(response.status_code, 201)

    def test_bus_that_has_left_today_cannot_be_booked_for_today(self):
        # 03:30 UTC is 09:00 in India: the 09:00 bus has just left, the 10:00 bus hasn't.
        fixed_now = datetime(2026, 6, 1, 3, 30, tzinfo=dt_timezone.utc)
        later_bus = make_bus(number="LATER", start_time="10:00")
        with patch("django.utils.timezone.now", return_value=fixed_now):
            departed = self.book(self.seat_ids(self.bus, 1), travel_date="2026-06-01")
            still_open = self.book(self.seat_ids(later_bus, 1), travel_date="2026-06-01")
        self.assertEqual(departed.status_code, 400)
        self.assertIn("departed", departed.data["error"])
        self.assertEqual(still_open.status_code, 201)

    def test_seats_from_two_buses_cannot_be_booked_together(self):
        other = make_bus(number="OTHER")
        response = self.book(self.seat_ids(self.bus, 1) + self.seat_ids(other, 1))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Booking.objects.exists())

    def test_invalid_seat_lists_return_400_not_500(self):
        cases = [["abc"], [{}], [0], [-1], 1, "1", [], None]
        for seats in cases:
            with self.subTest(seats=seats):
                body = {"travel_date": TOMORROW} if seats is None else {"seats": seats, "travel_date": TOMORROW}
                response = self.client_user.post("/api/booking/", body, format="json")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.data)

    def test_body_that_is_not_an_object_returns_400(self):
        response = self.client_user.post("/api/booking/", self.seat_ids(self.bus, 1), format="json")
        self.assertEqual(response.status_code, 400)

    def test_duplicate_seat_ids_are_rejected(self):
        seat = self.seat_ids(self.bus, 1)[0]
        response = self.book([seat, seat])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error"], "Duplicate seat IDs are not allowed.")

    def test_unknown_seat_books_nothing(self):
        response = self.book(self.seat_ids(self.bus, 1) + [999999])
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Booking.objects.exists())
        self.assertFalse(Trip.objects.exists())

    def test_fare_change_does_not_change_past_bookings(self):
        self.book(self.seat_ids(self.bus, 1))
        self.client_staff.patch(f"/api/buses/{self.bus.id}/", {"price": "999.00", "no_of_seats": 4}, format="json")
        response = self.client_user.get(f"/api/user/{self.user.id}/bookings/")
        self.assertEqual(response.data[0]["price"], "250.00")


class CancellationTests(APITestBase):
    def setUp(self):
        super().setUp()
        self.bus = make_bus()
        self.booking_id = self.book(self.seat_ids(self.bus, 1)).data[0]["id"]

    def cancel(self, bookings, client=None):
        return (client or self.client_user).delete("/api/booking/cancel/", {"bookings": bookings}, format="json")

    def test_cancelling_frees_the_seat_on_that_date(self):
        response = self.cancel([self.booking_id])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["cancelled_bookings"], [self.booking_id])
        self.assertEqual(response.data["cancelled_seats"], ["S1"])
        self.assertFalse(Booking.objects.exists())
        self.assertFalse(self.seat_map(self.bus, TOMORROW)["S1"])

    def test_booking_ids_sent_as_strings_are_accepted(self):
        self.assertEqual(self.cancel([str(self.booking_id)]).status_code, 200)

    def test_cannot_cancel_another_users_booking(self):
        response = self.cancel([self.booking_id], client=self.client_staff)
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Booking.objects.filter(id=self.booking_id, user=self.user).exists())

    def test_unknown_booking_is_rejected_and_nothing_is_cancelled(self):
        response = self.cancel([self.booking_id, 999999])
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["bookings"], [999999])
        self.assertTrue(Booking.objects.filter(id=self.booking_id).exists())

    def test_departed_journey_cannot_be_cancelled(self):
        past_trip = Trip.objects.create(bus=self.bus, travel_date=timezone.localdate() - timedelta(days=1))
        seat = Seat.objects.get(bus=self.bus, seat_number="S2")
        old = Booking.objects.create(user=self.user, trip=past_trip, seat=seat, price_paid="250.00")
        response = self.cancel([old.id])
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Booking.objects.filter(id=old.id).exists())

    def test_invalid_bodies_return_400(self):
        for body in [{}, {"bookings": []}, {"bookings": ["abc"]}, {"seats": [1]}]:
            with self.subTest(body=body):
                response = self.client_user.delete("/api/booking/cancel/", body, format="json")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.data)

    def test_cancellation_requires_login(self):
        self.assertEqual(self.cancel([self.booking_id], client=self.anon).status_code, 401)


class UserBookingsTests(APITestBase):
    def test_lists_own_bookings_latest_journey_first(self):
        bus = make_bus()
        s1, s2, s3 = self.seat_ids(bus, 3)
        self.book([s1], travel_date=days_from_today(1))
        self.book([s2], travel_date=days_from_today(3))
        self.book([s3], travel_date=days_from_today(2))

        response = self.client_user.get(f"/api/user/{self.user.id}/bookings/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([b["seat"]["seat_number"] for b in response.data], ["S2", "S3", "S1"])
        self.assertEqual(response.data[0]["travel_date"], days_from_today(3))
        self.assertEqual(response.data[0]["bus"]["start_time"], "09:00:00")

    def test_same_day_bookings_are_newest_first(self):
        bus = make_bus()
        for seat_id in self.seat_ids(bus, 3):
            self.book([seat_id])
        # Give each booking a distinct, known time so the order is deterministic.
        now = timezone.now()
        for offset, booking in enumerate(Booking.objects.order_by("id")):
            Booking.objects.filter(id=booking.id).update(booking_time=now + timedelta(minutes=offset))

        response = self.client_user.get(f"/api/user/{self.user.id}/bookings/")
        self.assertEqual([b["seat"]["seat_number"] for b in response.data], ["S3", "S2", "S1"])

    def test_cannot_view_another_users_bookings(self):
        self.assertEqual(self.client_user.get(f"/api/user/{self.staff.id}/bookings/").status_code, 403)

    def test_requires_login(self):
        self.assertEqual(self.anon.get(f"/api/user/{self.user.id}/bookings/").status_code, 401)


class QueryCountTests(APITestBase):
    """Guards against N+1 queries: the count must not grow with the number of rows."""

    def test_user_bookings_use_one_query(self):
        bus = make_bus(seats=8)
        self.book(self.seat_ids(bus, 8))
        with self.assertNumQueries(1):
            response = self.client_user.get(f"/api/user/{self.user.id}/bookings/")
        self.assertEqual(len(response.data), 8)

    def test_bus_list_uses_one_query(self):
        for n in range(5):
            bus = make_bus(number=f"B{n}")
            self.book(self.seat_ids(bus, 1))
        with self.assertNumQueries(1):
            response = self.anon.get("/api/buses/", {"date": TOMORROW})
        self.assertEqual(len(response.data), 5)
        self.assertEqual({bus["available_seats"] for bus in response.data}, {3})

    def test_bus_detail_uses_three_queries(self):
        bus = make_bus(seats=40)
        self.book(self.seat_ids(bus, 10))
        with self.assertNumQueries(3):  # bus, its seats, the seats booked on that date
            response = self.anon.get(f"/api/buses/{bus.id}/", {"date": TOMORROW})
        self.assertEqual(sum(seat["is_booked"] for seat in response.data["seats"]), 10)


class DatabaseConstraintTests(APITestBase):
    def test_seat_numbers_are_unique_per_bus(self):
        bus = make_bus()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Seat.objects.create(bus=bus, seat_number="S1", row=9, column=1, seat_type="window")
        # The same number on a different bus is fine.
        make_bus(number="OTHER")

    def test_a_bus_has_one_trip_per_day(self):
        bus = make_bus()
        Trip.objects.create(bus=bus, travel_date=TOMORROW)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Trip.objects.create(bus=bus, travel_date=TOMORROW)

    def test_a_seat_can_only_have_one_booking_per_trip(self):
        bus = make_bus()
        seat = Seat.objects.filter(bus=bus).first()
        trip = Trip.objects.create(bus=bus, travel_date=days_from_today(1))
        Booking.objects.create(user=self.user, trip=trip, seat=seat, price_paid=bus.price)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Booking.objects.create(user=self.staff, trip=trip, seat=seat, price_paid=bus.price)
        # The same seat on another day's trip is fine.
        other_day = Trip.objects.create(bus=bus, travel_date=days_from_today(2))
        Booking.objects.create(user=self.staff, trip=other_day, seat=seat, price_paid=bus.price)


@LOCMEM_MAIL
@skipUnless(connection.vendor == "postgresql", "row locking (select_for_update) needs PostgreSQL")
class ConcurrentBookingTests(TransactionTestCase):
    def race(self, requests):
        """Send each (user, seat_ids) booking at the same moment; return the status codes."""
        barrier = threading.Barrier(len(requests))
        statuses = []

        def book(user, seat_ids):
            try:
                # Record a 500 as a status instead of raising inside the thread.
                client = APIClient(raise_request_exception=False)
                client.force_authenticate(user)
                barrier.wait()  # release all requests at the same moment
                response = client.post(
                    "/api/booking/", {"seats": seat_ids, "travel_date": TOMORROW}, format="json"
                )
                statuses.append(response.status_code)
            finally:
                connection.close()  # each thread has its own DB connection

        threads = [threading.Thread(target=book, args=request) for request in requests]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        return sorted(statuses)

    def make_users(self, count):
        return [User.objects.create_user(f"racer{i}", f"racer{i}@example.com", PASSWORD) for i in range(count)]

    def test_two_users_booking_the_same_seat_at_once(self):
        # No trip exists yet, so both requests also race to create it.
        bus = make_bus(seats=1)
        seat = Seat.objects.get(bus=bus)
        users = self.make_users(2)

        statuses = self.race([(user, [seat.id]) for user in users])

        # With the trip row lock, the second request waits and then sees the seat as booked (400).
        # Without it, both pass the check and the second fails on the unique constraint (500).
        self.assertEqual(statuses, [201, 400])
        self.assertEqual(Booking.objects.filter(seat=seat).count(), 1)
        self.assertEqual(Trip.objects.filter(bus=bus).count(), 1)

    def test_two_users_booking_different_seats_at_once_both_succeed(self):
        bus = make_bus(seats=2)
        first, second = Seat.objects.filter(bus=bus).order_by("id")
        users = self.make_users(2)

        statuses = self.race([(users[0], [first.id]), (users[1], [second.id])])

        self.assertEqual(statuses, [201, 201])
        self.assertEqual(Trip.objects.get(bus=bus).bookings.count(), 2)
