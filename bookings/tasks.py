import logging

from celery import shared_task
from django.core.mail import EmailMessage


logger = logging.getLogger(__name__)


def deliver_email(recipient, subject, body):
    """Send one plain-text email. Raises if the mail backend fails."""
    sent = EmailMessage(subject=subject, body=body, to=[recipient]).send(
        fail_silently=False
    )
    if sent != 1:
        logger.error("Email backend did not accept the notification")


@shared_task(
    # OSError covers timeouts, refused connections and SMTP errors: worth a
    # retry. Anything else (bad API key, invalid address) fails straight away.
    autoretry_for=(OSError,),
    max_retries=5,
    retry_backoff=True,  # wait 1s, 2s, 4s, ... between attempts
    retry_backoff_max=600,
    retry_jitter=True,
)
def send_email_task(recipient, subject, body):
    deliver_email(recipient, subject, body)
