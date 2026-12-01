"""Carry the request ID into Celery tasks, and name the running task in log lines.

When a request queues a task (an email, a thumbnail, a refund), `before_task_publish` copies the
current request ID into the task's message headers. When a worker runs it, `task_prerun` puts
it back into the context, so the task's log lines carry the ID of the request that caused them:
one `request_id` filter in the logs shows the whole story, web and worker.

Tasks queued by beat or by another task with no request ID get none; the task ID is still in
every line. Trace context (which span queued the task) is propagated separately by the
OpenTelemetry Celery instrumentation (tracing.py).
"""

from contextvars import Token
from typing import Any

from celery.signals import before_task_publish, task_postrun, task_prerun

from config.observability import context

HEADER = "setu_request_id"

# Tokens to undo each task's context changes, by task ID. Prefork children run one task at a
# time, so this holds at most one entry per process.
_tokens: dict[str, tuple[Token[str | None], Token[str | None], Token[str | None]]] = {}


def add_request_id(headers: dict[str, Any] | None = None, **_: Any) -> None:
    rid = context.request_id.get()
    if rid and headers is not None:
        headers[HEADER] = rid


def enter_task(task_id: str | None = None, task: Any = None, **_: Any) -> None:
    if task_id is None:
        return
    # A custom message header shows up as an attribute of task.request. In eager mode (tests)
    # nothing is published, so there's no header and the caller's request ID simply stays set.
    incoming = getattr(getattr(task, "request", None), HEADER, None)
    rid = incoming if isinstance(incoming, str) else context.request_id.get()
    _tokens[task_id] = (
        context.request_id.set(rid),
        context.task_id.set(task_id),
        context.task_name.set(getattr(task, "name", None)),
    )


def leave_task(task_id: str | None = None, **_: Any) -> None:
    tokens = _tokens.pop(task_id or "", None)
    if tokens is None:
        return
    rid, tid, name = tokens
    context.task_name.reset(name)
    context.task_id.reset(tid)
    context.request_id.reset(rid)


def connect() -> None:
    """Called once from config/celery.py. weak=False: the receivers are plain module functions."""
    before_task_publish.connect(add_request_id, weak=False)
    task_prerun.connect(enter_task, weak=False)
    task_postrun.connect(leave_task, weak=False)
