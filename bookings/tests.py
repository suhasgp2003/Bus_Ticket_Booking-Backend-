import os
import runpy
from datetime import date, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import path
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Booking, Bus, Seat
from TransportNetwork import settings as project_settings

from .emails import (
    send_account_created_email,
    send_booking_cancellation_email,
    send_booking_confirmation_email,
)


def fake_booking():
    return SimpleNamespace(
        trip=SimpleNamespace(
            travel_date=date(2027, 1, 15),
            bus=SimpleNamespace(
                bus_name="City Express",
                bus_number="CE-101",
                origin="Bengaluru",
                destination="Mysuru",
                start_time=time(9, 0),
            ),
        ),
        seat=SimpleNamespace(seat_number="A1"),
        price_paid="250.00",
    )


class EmailNotificationTests(SimpleTestCase):
    @patch("dotenv.load_dotenv")
    @patch("smtplib.SMTP", side_effect=TimeoutError("SMTP unreachable"))
    def test_configured_timeout_reaches_smtp_connection(self, smtp, load_dotenv):
        with patch.dict(os.environ, {
            "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "EMAIL_HOST": "smtp.example.com",
            "EMAIL_PORT": "587",
            "EMAIL_TIMEOUT": "2.5",
        }, clear=True):
            config = runpy.run_path(project_settings.__file__)

        with override_settings(MAILERS=config["MAILERS"]):
            with self.assertLogs("bookings.emails", level="ERROR"):
                send_account_created_email(
                    SimpleNamespace(username="sam", email="sam@example.com")
                )

        smtp.assert_called_once()
        self.assertEqual(smtp.call_args.kwargs["timeout"], 2.5)

    @patch("bookings.emails.EmailMessage")
    def test_account_creation_email(self, email_message):
        email_message.return_value.send.return_value = 1
        user = SimpleNamespace(username="sam", email="sam@example.com")

        send_account_created_email(user)

        email_message.assert_called_once()
        kwargs = email_message.call_args.kwargs
        self.assertEqual(kwargs["to"], ["sam@example.com"])
        self.assertIn("account has been created successfully", kwargs["body"])
        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @patch("bookings.emails.EmailMessage")
    def test_booking_confirmation_email_contains_ticket_details(self, email_message):
        email_message.return_value.send.return_value = 1
        user = SimpleNamespace(username="sam", email="sam@example.com")

        send_booking_confirmation_email(user, [fake_booking()])

        body = email_message.call_args.kwargs["body"]
        self.assertIn("City Express", body)
        self.assertIn("A1", body)
        self.assertIn("15 Jan 2027 at 09:00", body)
        self.assertIn("price 250.00", body)
        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @patch("bookings.emails.EmailMessage")
    def test_cancellation_email_contains_cancelled_seat(self, email_message):
        email_message.return_value.send.return_value = 1
        user = SimpleNamespace(username="sam", email="sam@example.com")

        send_booking_cancellation_email(user, [fake_booking()])

        body = email_message.call_args.kwargs["body"]
        self.assertIn("A1", body)
        self.assertIn("15 Jan 2027", body)
        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @patch("bookings.emails.EmailMessage")
    def test_email_delivery_error_does_not_interrupt_the_request(self, email_message):
        email_message.return_value.send.side_effect = RuntimeError("SMTP unavailable")
        user = SimpleNamespace(username="sam", email="sam@example.com")

        with self.assertLogs("bookings.emails", level="ERROR"):
            send_account_created_email(user)

        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @patch("bookings.emails.EmailMessage")
    def test_missing_recipient_skips_email(self, email_message):
        send_account_created_email(SimpleNamespace(username="sam", email=""))
        email_message.assert_not_called()

    @patch("bookings.emails.EmailMessage")
    def test_zero_sent_is_logged(self, email_message):
        email_message.return_value.send.return_value = 0
        with self.assertLogs("bookings.emails", level="ERROR"):
            send_account_created_email(SimpleNamespace(username="sam", email="sam@example.com"))


def error_response(request):
    raise RuntimeError("Booking service failed")


urlpatterns = [
    path("error/", error_response),
    path("ok/", lambda request: HttpResponse("OK")),
]


@override_settings(ROOT_URLCONF=__name__)
class CorsResponseTests(SimpleTestCase):
    origin = "https://bus-ticket-booking-react.vercel.app"

    def test_booking_preflight_allows_frontend_and_authentication_header(self):
        response = self.client.options(
            "/api/booking/",
            HTTP_ORIGIN=self.origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization,content-type",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Access-Control-Allow-Origin"], self.origin)
        self.assertIn("authorization", response["Access-Control-Allow-Headers"])

    def test_server_error_still_has_cors_header(self):
        self.client.raise_request_exception = False
        response = self.client.get("/error/", HTTP_ORIGIN=self.origin)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response["Access-Control-Allow-Origin"], self.origin)

    def test_unknown_origin_is_not_allowed(self):
        response = self.client.get("/ok/", HTTP_ORIGIN="https://example.com")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Access-Control-Allow-Origin", response)


@override_settings(MAILERS={"default": {
    "BACKEND": "bookings.email_backend.BrevoEmailBackend",
    "OPTIONS": {"api_key": "test-key", "timeout": 5},
}})
class BookingEmailFailureTests(TransactionTestCase):
    @patch("bookings.email_backend.urlopen", side_effect=TimeoutError("Email API timed out"))
    def test_email_api_timeout_does_not_fail_committed_booking(self, urlopen):
        user = User.objects.create_user(username="sam", email="sam@example.com")
        bus = Bus.objects.create(
            bus_name="City Express", bus_number="CE-101",
            origin="Bengaluru", destination="Mysuru", features="AC",
            start_time="09:00", reach_time="12:00", no_of_seats=1,
            price="250.00",
        )
        seat = Seat.objects.get(bus=bus)
        client = APIClient()
        client.force_authenticate(user=user)

        travel_date = (timezone.localdate() + timedelta(days=1)).isoformat()
        with self.assertLogs("bookings.emails", level="ERROR"):
            response = client.post(
                "/api/booking/", {"seats": [seat.id], "travel_date": travel_date}, format="json",
                HTTP_ORIGIN="https://bus-ticket-booking-react.vercel.app",
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response["Access-Control-Allow-Origin"],
            "https://bus-ticket-booking-react.vercel.app",
        )
        self.assertTrue(
            Booking.objects.filter(user=user, seat=seat, trip__travel_date=travel_date).exists()
        )
        urlopen.assert_called_once()
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 5)
