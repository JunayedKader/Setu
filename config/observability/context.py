"""What the current code is working on, for log lines: the request ID and the Celery task.

contextvars, not thread-locals: each thread (Gunicorn's sync workers, Celery's prefork children)
and each asyncio task sees its own value, and a value set for one request never leaks into the
next one because the middleware resets it.
"""

import re
import uuid
from contextvars import ContextVar

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
task_id: ContextVar[str | None] = ContextVar("task_id", default=None)
task_name: ContextVar[str | None] = ContextVar("task_name", default=None)

# An incoming X-Request-ID is reused only if it looks like an ID: short, and no characters that
# could break a log line or a header. Anything else gets a fresh ID.
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def new_request_id() -> str:
    return uuid.uuid4().hex


def accept_or_new(incoming: str | None) -> str:
    """The incoming ID if it's well-formed (nginx's $request_id is 32 hex chars), else a new one."""
    if incoming and _VALID_ID.fullmatch(incoming):
        return incoming
    return new_request_id()
