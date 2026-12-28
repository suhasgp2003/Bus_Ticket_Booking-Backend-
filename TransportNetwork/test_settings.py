"""Isolated test configuration; never connects to the production database."""

from .settings import *

SECRET_KEY = "bus-booking-test-key"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
MAILERS = {
    "default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"},
}
# Send emails inline; tests that need the queue patch it in.
CELERY_BROKER_URL = ""
# Fast hashing for test users only; production keeps Django's slow, secure default.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
