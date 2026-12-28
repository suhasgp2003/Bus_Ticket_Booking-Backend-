import os
import runpy
from datetime import date, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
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
from .tasks import send_email_task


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

    @patch("bookings.tasks.EmailMessage")
    def test_account_creation_email(self, email_message):
        email_message.return_value.send.return_value = 1
        user = SimpleNamespace(username="sam", email="sam@example.com")

        send_account_created_email(user)

        email_message.assert_called_once()
        kwargs = email_message.call_args.kwargs
        self.assertEqual(kwargs["to"], ["sam@example.com"])
        self.assertIn("account has been created successfully", kwargs["body"])
        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @patch("bookings.tasks.EmailMessage")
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

    @patch("bookings.tasks.EmailMessage")
    def test_cancellation_email_contains_cancelled_seat(self, email_message):
        email_message.return_value.send.return_value = 1
        user = SimpleNamespace(username="sam", email="sam@example.com")

        send_booking_cancellation_email(user, [fake_booking()])

        body = email_message.call_args.kwargs["body"]
        self.assertIn("A1", body)
        self.assertIn("15 Jan 2027", body)
        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @patch("bookings.tasks.EmailMessage")
    def test_email_delivery_error_does_not_interrupt_the_request(self, email_message):
        email_message.return_value.send.side_effect = RuntimeError("SMTP unavailable")
        user = SimpleNamespace(username="sam", email="sam@example.com")

        with self.assertLogs("bookings.emails", level="ERROR"):
            send_account_created_email(user)

        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @patch("bookings.tasks.EmailMessage")
    def test_missing_recipient_skips_email(self, email_message):
        send_account_created_email(SimpleNamespace(username="sam", email=""))
        email_message.assert_not_called()

    @patch("bookings.tasks.EmailMessage")
    def test_zero_sent_is_logged(self, email_message):
        email_message.return_value.send.return_value = 0
        with self.assertLogs("bookings.tasks", level="ERROR"):
            send_account_created_email(SimpleNamespace(username="sam", email="sam@example.com"))


SAM = SimpleNamespace(username="sam", email="sam@example.com")


@override_settings(CELERY_BROKER_URL="redis://localhost:6379/0")
class EmailQueueTests(SimpleTestCase):
    """With a broker configured, emails go to Celery instead of being sent in the request."""

    @patch("bookings.tasks.EmailMessage")
    @patch("bookings.emails.send_email_task")
    def test_email_is_queued_not_sent(self, task, email_message):
        send_booking_confirmation_email(SAM, [fake_booking()])

        task.delay.assert_called_once()
        recipient, subject, body = task.delay.call_args.args
        self.assertEqual(recipient, "sam@example.com")
        self.assertEqual(subject, "Your bus booking is confirmed")
        self.assertIn("15 Jan 2027 at 09:00", body)
        email_message.assert_not_called()

    @patch("bookings.tasks.EmailMessage")
    @patch("bookings.emails.send_email_task")
    def test_broker_down_falls_back_to_inline_send(self, task, email_message):
        task.delay.side_effect = ConnectionError("Redis unreachable")
        email_message.return_value.send.return_value = 1

        with self.assertLogs("bookings.emails", level="ERROR"):
            send_account_created_email(SAM)

        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @patch("bookings.emails.send_email_task")
    def test_missing_recipient_is_not_queued(self, task):
        send_account_created_email(SimpleNamespace(username="sam", email=""))
        task.delay.assert_not_called()


class SendEmailTaskTests(SimpleTestCase):
    # apply() runs the task in-process, retries included (without the backoff wait).

    @patch("bookings.tasks.EmailMessage")
    def test_network_error_is_retried(self, email_message):
        email_message.return_value.send.side_effect = [TimeoutError("timed out"), 1]

        result = send_email_task.apply(args=("sam@example.com", "Subject", "Body"))

        self.assertTrue(result.successful())
        self.assertEqual(email_message.return_value.send.call_count, 2)

    @patch("bookings.tasks.EmailMessage")
    def test_gives_up_after_max_retries(self, email_message):
        email_message.return_value.send.side_effect = TimeoutError("timed out")

        with self.assertLogs("celery.app.trace", level="ERROR"):
            result = send_email_task.apply(args=("sam@example.com", "Subject", "Body"))

        self.assertTrue(result.failed())
        self.assertEqual(
            email_message.return_value.send.call_count, send_email_task.max_retries + 1
        )

    @patch("bookings.tasks.EmailMessage")
    def test_permanent_error_is_not_retried(self, email_message):
        email_message.return_value.send.side_effect = RuntimeError("Brevo rejected email (HTTP 401)")

        with self.assertLogs("celery.app.trace", level="ERROR"):
            result = send_email_task.apply(args=("sam@example.com", "Subject", "Body"))

        self.assertTrue(result.failed())
        email_message.return_value.send.assert_called_once()


@override_settings(CELERY_BROKER_URL="redis://localhost:6379/0")
class BookingQueuesEmailTests(TestCase):
    @patch("bookings.emails.send_email_task")
    def test_booking_queues_confirmation_after_commit(self, task):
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

        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = client.post(
                "/api/booking/", {"seats": [seat.id], "travel_date": travel_date}, format="json",
            )
        # Nothing is queued until the booking transaction has committed.
        task.delay.assert_not_called()

        for callback in callbacks:
            callback()

        self.assertEqual(response.status_code, 201)
        task.delay.assert_called_once()
        recipient, _, body = task.delay.call_args.args
        self.assertEqual(recipient, "sam@example.com")
        self.assertIn("seat S1", body)


@patch("dotenv.load_dotenv")
class HostingSettingsTests(SimpleTestCase):
    """settings.py reads Railway's variables; .env loading is patched out."""

    def load_settings(self, env):
        with patch.dict(os.environ, env, clear=True):
            return runpy.run_path(project_settings.__file__)

    def test_database_url_is_used_when_set(self, load_dotenv):
        config = self.load_settings({
            "DATABASE_URL": "postgresql://gobus:secret@postgres.railway.internal:5432/railway",
            "DB_NAME": "ignored",
        })
        db = config["DATABASES"]["default"]
        self.assertEqual(db["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(db["HOST"], "postgres.railway.internal")
        self.assertEqual(db["NAME"], "railway")
        self.assertEqual(db["USER"], "gobus")

    def test_db_variables_are_used_without_database_url(self, load_dotenv):
        config = self.load_settings({"DB_NAME": "bus_booking_db", "DB_HOST": "localhost"})
        db = config["DATABASES"]["default"]
        self.assertEqual(db["NAME"], "bus_booking_db")
        self.assertEqual(db["HOST"], "localhost")

    def test_railway_domain_is_trusted(self, load_dotenv):
        config = self.load_settings({"RAILWAY_PUBLIC_DOMAIN": "gobus-api.up.railway.app"})
        self.assertIn("gobus-api.up.railway.app", config["ALLOWED_HOSTS"])
        self.assertIn("https://gobus-api.up.railway.app", config["CSRF_TRUSTED_ORIGINS"])

    def test_no_railway_domain_outside_railway(self, load_dotenv):
        config = self.load_settings({})
        self.assertFalse(any("railway" in host for host in config["ALLOWED_HOSTS"]))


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
