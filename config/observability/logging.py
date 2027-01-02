"""JSON log lines (SPEC §4: "JSON logs with request ID").

One JSON object per line, so Loki (Phase 16) or `jq` can filter on any field:

    {"ts": "2026-12-01T10:00:00.123Z", "level": "INFO", "logger": "setu.request", "msg": "request",
     "request_id": "…", "trace_id": "…", "span_id": "…", "method": "GET", "status": 200, …}

Our own formatter instead of python-json-logger or structlog: about 40 lines, no dependency.
`extra={…}` fields on a log call become top-level keys. LOG_FORMAT=text switches to plain lines.
"""

import datetime as dt
import json
import logging
from typing import Any

from opentelemetry import trace

from config.observability import context
from config.observability.redact import hide_secret_links

# Attributes every LogRecord has; anything else on a record came from `extra={…}`.
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message",
    "asctime",
    "taskName",
    # Set by ContextFilter below; written explicitly, not as extras.
    "request_id",
    "trace_id",
    "span_id",
    "task_id",
    "task_name",
}
# Extras never written. Celery attaches `data` (the task's args and kwargs) to its "Task …
# succeeded/retry" records; kwargs can hold secrets, e.g. a password-reset link in an email task.
# The message already names the task and its ID.
# Django attaches `request` to its 4xx/5xx records: the address with its query string (what someone
# searched for, for example). The message already has the path.
_DROPPED = {"data", "request"}
# What the worker prints. Without a mail server that is the emails themselves (console backend), and
# on staging this log is the only place to read a confirmation or reset link. Alloy doesn't send
# these lines to Loki (setu-gitops, apps/alloy.yaml).
_PRINTED = "celery.redirected"


class ContextFilter(logging.Filter):
    """Adds the request ID, Celery task and OpenTelemetry trace/span IDs to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = context.request_id.get() or ""
        record.task_id = context.task_id.get() or ""
        record.task_name = context.task_name.get() or ""
        span = trace.get_current_span().get_span_context()
        if span.is_valid:
            record.trace_id = format(span.trace_id, "032x")
            record.span_id = format(span.span_id, "016x")
        else:
            record.trace_id = record.span_id = ""
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = dt.datetime.fromtimestamp(record.created, tz=dt.UTC)
        line: dict[str, Any] = {
            "ts": ts.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # Empty context fields are left out, so a beat or startup line stays short.
        for key in ("request_id", "trace_id", "span_id", "task_id", "task_name"):
            value = getattr(record, key, "")
            if value:
                line[key] = value
        for key, value in vars(record).items():
            if key not in _STANDARD and key not in _DROPPED and not key.startswith("_"):
                line[key] = value
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        if record.stack_info:
            line["stack"] = self.formatStack(record.stack_info)
        # default=str: an odd extra (a datetime, a Decimal) never breaks logging.
        text = json.dumps(line, default=str, ensure_ascii=False)
        # On the finished line, so it covers every logger, Django's and Gunicorn's too.
        return text if record.name == _PRINTED else hide_secret_links(text)


def logging_config(*, log_format: str, level: str) -> dict[str, Any]:
    """The LOGGING dict for Django settings (and, for Gunicorn's own lines, gunicorn.conf.py)."""
    text = "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {"context": {"()": "config.observability.logging.ContextFilter"}},
        "formatters": {
            "json": {"()": "config.observability.logging.JsonFormatter"},
            "text": {"format": text},
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "formatter": "text" if log_format == "text" else "json",
                "filters": ["context"],
            }
        },
        "root": {"handlers": ["console"], "level": level},
        "loggers": {
            # Django's default config gives the `django` logger its own console handler (when
            # DEBUG) and mail_admins. Drop both: records propagate to root and come out once, as
            # JSON. 4xx/5xx still reach the log through `django.request`.
            "django": {"handlers": [], "level": level, "propagate": True},
        },
    }
