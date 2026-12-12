import json
import os
import runpy
from urllib.error import HTTPError
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMessage
from django.test import SimpleTestCase, override_settings

from TransportNetwork import settings as project_settings
from .emails import send_account_created_email
from .email_backend import BrevoEmailBackend
from types import SimpleNamespace


class BrevoEmailBackendTests(SimpleTestCase):
    def setUp(self):
        self.backend = BrevoEmailBackend(api_key="test-key", timeout=5, alias="default")
        self.message = EmailMessage(
            subject="Your bus booking is confirmed", body="Seat S1, price 250.00",
            from_email="Tickets <tickets@example.com>", to=["sam@example.com"],
        )

    @patch("bookings.email_backend.urlopen")
    def test_delivery_uses_https_with_expected_content_and_timeout(self, urlopen):
        urlopen.return_value.__enter__.return_value.status = 201
        self.assertEqual(self.backend.send_messages([self.message]), 1)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.brevo.com/v3/smtp/email")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Api-key"), "test-key")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 5)
        payload = json.loads(request.data)
        self.assertEqual(payload["sender"], {"name": "Tickets", "email": "tickets@example.com"})
        self.assertEqual(payload["to"], [{"email": "sam@example.com"}])
        self.assertEqual(payload["subject"], self.message.subject)
        self.assertEqual(payload["textContent"], self.message.body)

    @patch("bookings.email_backend.urlopen")
    def test_missing_credentials_do_not_attempt_delivery(self, urlopen):
        backend = BrevoEmailBackend(alias="default")
        with self.assertRaisesMessage(ImproperlyConfigured, "BREVO_API_KEY"):
            backend.send_messages([self.message])
        urlopen.assert_not_called()

    @patch("bookings.email_backend.urlopen")
    def test_provider_rejection_is_reported_without_credentials(self, urlopen):
        urlopen.side_effect = HTTPError("https://api.brevo.com/v3/smtp/email", 401, "Unauthorized", {}, None)
        with self.assertRaisesMessage(RuntimeError, "HTTP 401") as raised:
            self.backend.send_messages([self.message])
        self.assertNotIn("test-key", str(raised.exception))

    @patch("bookings.email_backend.urlopen", side_effect=TimeoutError("API unavailable"))
    def test_timeout_is_not_reported_as_success(self, urlopen):
        with self.assertRaises(TimeoutError):
            self.backend.send_messages([self.message])
        self.backend.fail_silently = True
        self.assertEqual(self.backend.send_messages([self.message]), 0)

    @patch("bookings.email_backend.urlopen")
    def test_empty_messages_and_recipients_do_not_attempt_delivery(self, urlopen):
        self.assertEqual(self.backend.send_messages([]), 0)
        self.message.to = []
        self.assertEqual(self.backend.send_messages([self.message]), 0)
        urlopen.assert_not_called()

    def test_timeout_cannot_disable_network_timeout(self):
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ImproperlyConfigured):
                    BrevoEmailBackend(timeout=timeout, alias="default")

    @patch("dotenv.load_dotenv")
    @patch("bookings.email_backend.urlopen")
    def test_environment_config_sends_notification_through_django(self, urlopen, load_dotenv):
        urlopen.return_value.__enter__.return_value.status = 201
        with patch.dict(os.environ, {
            "EMAIL_BACKEND": "bookings.email_backend.BrevoEmailBackend",
            "BREVO_API_KEY": "configured-test-key",
            "DEFAULT_FROM_EMAIL": "tickets@example.com",
            "BREVO_SENDER_NAME": "Bus Tickets",
            "EMAIL_TIMEOUT": "3",
        }, clear=True):
            config = runpy.run_path(project_settings.__file__)

        with override_settings(MAILERS=config["MAILERS"], DEFAULT_FROM_EMAIL=config["DEFAULT_FROM_EMAIL"]):
            send_account_created_email(SimpleNamespace(username="sam", email="sam@example.com"))

        urlopen.assert_called_once()
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Api-key"), "configured-test-key")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 3)
        self.assertEqual(json.loads(request.data)["sender"], {"email": "tickets@example.com", "name": "Bus Tickets"})

    @override_settings(MAILERS={"default": {
        "BACKEND": "bookings.email_backend.BrevoEmailBackend",
        "OPTIONS": {"api_key": "test-key", "timeout": 5},
    }})
    @patch("bookings.email_backend.urlopen", side_effect=TimeoutError("API unavailable"))
    def test_provider_failure_does_not_interrupt_account_notification(self, urlopen):
        with self.assertLogs("bookings.emails", level="ERROR"):
            send_account_created_email(SimpleNamespace(username="sam", email="sam@example.com"))

