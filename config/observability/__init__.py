"""Logs, metrics and traces (Phase 11, SPEC §4 Observability). Platform code, not a domain app.

- context.py     the request ID (and Celery task) of the code that's running, in contextvars
- logging.py     JSON log formatter + the filter that adds request/trace IDs to every record
- middleware.py  request ID in and out, one access-log line per request
- celery.py      carries the request ID from the request into the tasks it queues
- tracing.py     OpenTelemetry setup (only when an OTLP endpoint is configured)
- metrics.py     the /metrics view, with the business metrics read at scrape time
- task_metrics.py  its own small program: counts Celery's tasks for Prometheus (Phase 16)

logging.py and context.py import nothing from Django, so Gunicorn's master process can use the
JSON formatter (gunicorn.conf.py) before Django is set up.
"""
