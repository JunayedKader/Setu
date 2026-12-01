"""Celery application. Worker: `celery -A config worker`; scheduler: `celery -A config beat`."""

import os
from typing import Any

from celery import Celery
from celery.signals import worker_process_init

from config.observability import celery as celery_observability
from config.observability import tracing

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("setu")
# Read every CELERY_* setting from Django settings.
app.config_from_object("django.conf:settings", namespace="CELERY")
# Find tasks.py in every installed app.
app.autodiscover_tasks()

# Task log lines carry the request ID of the request that queued them (and the task's own ID).
celery_observability.connect()


@worker_process_init.connect(weak=False)
def _start_tracing(**_: Any) -> None:
    # In each prefork child, after the fork (threads don't survive fork). No-op when tracing is off.
    tracing.setup("setu-worker")
