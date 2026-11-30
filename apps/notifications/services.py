"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.

Emails are never sent inside the request (NTF-1, NTF-2): `send_email` queues a Celery task once
the current transaction commits, so a rolled-back request sends nothing, and an SMTP or broker
failure can't fail the request that triggered it.
"""

from typing import Any

from django.db import transaction

from apps.notifications import tasks


def send_email(*, to: str, template: str, context: dict[str, Any]) -> None:
    """Queue `templates/emails/<template>.txt` (+ `<template>_subject.txt`) for `to`.

    `context` must be JSON-serialisable (it travels through the broker): strings, numbers,
    booleans, and lists/dicts of those. No model instances, dates or lazy objects.
    """
    # robust=True: if the broker is down, the error is logged and the request still succeeds.
    transaction.on_commit(
        lambda: tasks.send_email.delay(to=to, template=template, context=context), robust=True
    )
