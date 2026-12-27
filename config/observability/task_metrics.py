"""Counts Celery's tasks for Prometheus (Phase 16). Runs as its own small pod:

    python -m config.observability.task_metrics      -> http://<pod>:9808/metrics

Why a separate program: Prometheus visits web pages, and the worker has none. A worker started with
`--task-events` announces every task through Redis: "received", then "succeeded in 0.2 s", "failed"
or "retried". This program listens, counts, and shows the counts:

    setu_celery_tasks_total{task, result}         result = succeeded, failed or retried
    setu_celery_task_duration_seconds{task}       how long successful runs took (histogram)
    setu_celery_last_event_timestamp_seconds      when a worker last said anything

It only listens: tasks run the same without it, and what happens while it's down isn't counted.
Run exactly one, or every task is counted twice.

Not the ready-made celery-exporter image: its newest version (0.12.2, July 2025) has critical
vulnerabilities that were fixed elsewhere long ago, and our CI refuses such an image. This runs from
the shop's own image, which CI scans on every build.
"""

import logging
import signal
import sys
import time
from collections import OrderedDict
from collections.abc import Iterable
from typing import Any

import django
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, start_http_server

logger = logging.getLogger(__name__)

PORT = 9808
RETRY_SECONDS = 5.0
# Workers send a heartbeat every 2 s. A minute of silence: no worker, or a dead connection that
# never reported an error. Connecting again repairs the second case and is harmless in the first.
SILENCE_SECONDS = 60.0
RESULTS = {"task-succeeded": "succeeded", "task-failed": "failed", "task-retried": "retried"}
# The last word about a task ID. ("retried" isn't: the same ID is received again later.)
FINAL = frozenset({"task-succeeded", "task-failed", "task-revoked", "task-rejected"})


class TaskMetrics:
    """Turns Celery's events into Prometheus metrics."""

    def __init__(self, task_names: Iterable[str] = (), *, max_running: int = 10_000) -> None:
        self.registry = CollectorRegistry()
        self.tasks = Counter(
            "setu_celery_tasks",
            "Celery tasks by result.",
            ["task", "result"],
            registry=self.registry,
        )
        self.duration = Histogram(
            "setu_celery_task_duration_seconds",
            "How long successful tasks ran.",
            ["task"],
            buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
            registry=self.registry,
        )
        self.last_event = Gauge(
            "setu_celery_last_event_timestamp_seconds",
            "When a worker was last heard (Unix time).",
            registry=self.registry,
        )
        # Only "received" names the task; later events carry just its ID. So remember ID -> name
        # until the task is done. Bounded: IDs whose end we never hear about must not pile up.
        self._names: OrderedDict[str, str] = OrderedDict()
        self._max_running = max_running
        # Report every known task at 0 from the start. Prometheus sees growth between two visits:
        # a counter that first appears as "1 failed" shows no growth, and the failure goes unseen.
        for name in task_names:
            for result in RESULTS.values():
                self.tasks.labels(name, result)
            self.duration.labels(name)

    def handle(self, event: dict[str, Any]) -> None:
        self.last_event.set_to_current_time()
        kind, task_id = event.get("type", ""), event.get("uuid", "")
        if kind == "task-received":
            self._names[task_id] = event.get("name") or "unknown"
            if len(self._names) > self._max_running:
                self._names.popitem(last=False)  # the oldest
            return
        # "unknown": received before this program started.
        name = self._names.get(task_id, "unknown")
        if kind in FINAL:
            self._names.pop(task_id, None)
        if kind in RESULTS:
            self.tasks.labels(name, RESULTS[kind]).inc()
        if kind == "task-succeeded":
            self.duration.labels(name).observe(event.get("runtime") or 0.0)


def listen(app: Any, metrics: TaskMetrics) -> None:
    """Pass on events until the connection breaks or goes silent. Always returns, never raises for
    a Redis problem: the caller connects again."""
    connection = app.connection_for_read()
    try:
        with connection:
            receiver = app.events.Receiver(connection, handlers={"*": metrics.handle})
            receiver.capture(limit=None, timeout=SILENCE_SECONDS, wakeup=False)
    except TimeoutError:
        logger.warning("no task events for %d s: is a worker running?", SILENCE_SECONDS)
    except connection.connection_errors as exc:
        logger.warning("connection to the broker lost: %s", exc)


def main() -> None:
    django.setup()  # settings, logging, and the apps whose tasks we name below
    from config.celery import app

    app.loader.import_default_modules()  # find every tasks.py, as a worker does at its start
    names = sorted(n for n in app.tasks if not n.startswith("celery."))
    metrics = TaskMetrics(names)
    # Process 1 in a container ignores SIGTERM unless it says what to do; without this every
    # shutdown would wait for the kill after the grace period.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    start_http_server(PORT, registry=metrics.registry)
    logger.info("listening for task events", extra={"tasks": len(names), "port": PORT})
    while True:
        listen(app, metrics)
        time.sleep(RETRY_SECONDS)


if __name__ == "__main__":
    main()
