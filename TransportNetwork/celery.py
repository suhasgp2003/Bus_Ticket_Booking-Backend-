"""Celery app. Start a worker with:  celery -A TransportNetwork worker -l info

Settings come from Django's settings.py (the CELERY_* names), and tasks are
found in each installed app's tasks.py.
"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "TransportNetwork.settings")

app = Celery("TransportNetwork")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
