"""Run the test suite against PostgreSQL, using the DB_* values from .env.

Django creates a separate test_<DB_NAME> database and drops it afterwards; your
real data is not touched. The DB user needs permission to create databases.
Email never leaves the process, and Redis is not used.
"""

from .settings import *  # noqa: F401,F403

MAILERS = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}
# Send emails inline; tests that need the queue patch it in.
CELERY_BROKER_URL = ""
# Fast hashing for test users only; production keeps Django's slow, secure default.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
