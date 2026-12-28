"""Transactional emails.

Views call the send_* functions after the database transaction commits. The
message is built here from data already in memory and handed to Celery as plain
strings, so the HTTP response doesn't wait for the mail provider; a worker sends
it and retries network failures. Passing text rather than IDs also works for
cancellations, whose bookings no longer exist by the time the worker runs.

Without CELERY_BROKER_URL (local development, or before a worker is deployed),
or if the broker can't be reached, the email is sent inline instead.
"""

import logging

from django.conf import settings

from .tasks import deliver_email, send_email_task


logger = logging.getLogger(__name__)


def _send_email(*, recipient, subject, body):
    """Queue (or send) an email. Never raises: the request has already succeeded."""
    if not recipient:
        return

    if settings.CELERY_BROKER_URL:
        try:
            send_email_task.delay(recipient, subject, body)
            return
        except Exception:
            logger.exception("Could not queue email; sending it inline instead")

    try:
        deliver_email(recipient, subject, body)
    except Exception:
        logger.exception("Unable to send email notification")


def _journey_line(booking):
    bus = booking.trip.bus
    return (
        f"- {bus.bus_name} ({bus.bus_number}): {bus.origin} to {bus.destination}, "
        f"{booking.trip.travel_date:%d %b %Y} at {bus.start_time:%H:%M}, "
        f"seat {booking.seat.seat_number}"
    )


def send_account_created_email(user):
    _send_email(
        recipient=user.email,
        subject="Your Bus Ticket Booking account is ready",
        body=(
            f"Hi {user.username},\n\n"
            "Your account has been created successfully. You can now sign in "
            "and book bus tickets.\n\n"
            "Thank you,\nBus Ticket Booking"
        ),
    )


def send_booking_confirmation_email(user, bookings):
    booking_details = "\n".join(
        f"{_journey_line(booking)}, price {booking.price_paid}" for booking in bookings
    )
    _send_email(
        recipient=user.email,
        subject="Your bus booking is confirmed",
        body=(
            f"Hi {user.username},\n\n"
            "Your booking has been confirmed.\n\n"
            f"Booking details:\n{booking_details}\n\n"
            "Thank you,\nBus Ticket Booking"
        ),
    )


def send_booking_cancellation_email(user, bookings):
    booking_details = "\n".join(_journey_line(booking) for booking in bookings)
    _send_email(
        recipient=user.email,
        subject="Your bus booking has been cancelled",
        body=(
            f"Hi {user.username},\n\n"
            "Your booking cancellation was successful.\n\n"
            f"Cancelled booking details:\n{booking_details}\n\n"
            "Thank you,\nBus Ticket Booking"
        ),
    )
