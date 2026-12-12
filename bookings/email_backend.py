"""Deliver the application's transactional emails through Brevo's HTTPS API."""

import json
import math
from email.utils import getaddresses
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from django.core.exceptions import ImproperlyConfigured
from django.core.mail.backends.base import BaseEmailBackend


class BrevoEmailBackend(BaseEmailBackend):
    def __init__(
        self, *, api_key=None, sender_name="Bus Ticket Booking", timeout=5,
        fail_silently=False, **kwargs,
    ):
        super().__init__(**kwargs)
        self.fail_silently = fail_silently
        self.api_key = api_key
        self.sender_name = sender_name
        self.timeout = float(timeout)
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ImproperlyConfigured("Brevo email timeout must be positive and finite.")

    @staticmethod
    def _addresses(values):
        return [
            {"email": address, **({"name": name} if name else {})}
            for name, address in getaddresses(values) if address
        ]

    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages or []:
            if not message.recipients():
                continue
            try:
                self._send(message)
            except Exception:
                if not self.fail_silently:
                    raise
            else:
                sent += 1
        return sent

    def _send(self, message):
        if not self.api_key:
            raise ImproperlyConfigured("Set BREVO_API_KEY in the backend environment.")

        # Retain Django's normal header/address validation before calling the API.
        message.message()
        if message.attachments or getattr(message, "alternatives", None):
            raise ValueError("The Brevo backend supports plain text or HTML without attachments.")

        sender = self._addresses([message.from_email])
        if len(sender) != 1:
            raise ValueError("DEFAULT_FROM_EMAIL must contain one verified sender address.")
        sender[0].setdefault("name", self.sender_name)
        payload = {
            "sender": sender[0],
            "subject": str(message.subject),
            "htmlContent" if message.content_subtype == "html" else "textContent": str(message.body),
        }
        for field in ("to", "cc", "bcc"):
            addresses = self._addresses(getattr(message, field))
            if addresses:
                payload[field] = addresses
        if message.reply_to:
            reply_to = self._addresses(message.reply_to)
            if len(reply_to) != 1:
                raise ValueError("Brevo requires exactly one reply-to address.")
            payload["replyTo"] = reply_to[0]

        request = Request(
            "https://api.brevo.com/v3/smtp/email",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "api-key": self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                if response.status != 201:
                    raise RuntimeError(f"Unexpected Brevo email response (HTTP {response.status}).")
        except HTTPError as error:
            # Do not include provider response bodies or credentials in logs.
            error.close()
            raise RuntimeError(
                f"Brevo rejected email (HTTP {error.code}); check the API key, "
                "verified sender, transactional activation, and sending quota."
            ) from error
