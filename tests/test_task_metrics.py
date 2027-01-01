"""Phase 16: Celery's events become Prometheus metrics (config/observability/task_metrics.py)."""

from types import SimpleNamespace
from typing import Any

import pytest
import redis

from config.celery import app
from config.observability import task_metrics
from config.observability.task_metrics import TaskMetrics

EMAIL = "apps.notifications.tasks.send_email"


def _count(m: TaskMetrics, result: str, task: str = EMAIL) -> float | None:
    return m.registry.get_sample_value("setu_celery_tasks_total", {"task": task, "result": result})


def _send(m: TaskMetrics, *kinds: str, uuid: str = "id-1", **extra: Any) -> None:
    for kind in kinds:
        name = {"name": EMAIL} if kind == "task-received" else {}
        m.handle({"type": kind, "uuid": uuid, **name, **extra})


class TestTaskMetrics:
    def test_success_is_counted_and_timed(self) -> None:
        m = TaskMetrics()
        _send(m, "task-received", "task-started")
        _send(m, "task-succeeded", runtime=0.2)

        assert _count(m, "succeeded") == 1
        name = "setu_celery_task_duration_seconds"
        assert m.registry.get_sample_value(f"{name}_sum", {"task": EMAIL}) == pytest.approx(0.2)
        assert m.registry.get_sample_value(f"{name}_count", {"task": EMAIL}) == 1

    def test_a_retried_task_keeps_its_name_until_it_ends(self) -> None:
        m = TaskMetrics()
        _send(m, "task-received", "task-retried", "task-failed")

        assert _count(m, "retried") == 1
        assert _count(m, "failed") == 1
        assert _count(m, "failed", task="unknown") is None

    def test_known_tasks_are_reported_at_zero(self) -> None:
        m = TaskMetrics([EMAIL])

        assert [_count(m, r) for r in ("succeeded", "failed", "retried")] == [0, 0, 0]

    def test_a_task_received_before_the_start_is_still_counted(self) -> None:
        m = TaskMetrics()
        _send(m, "task-failed")

        assert _count(m, "failed", task="unknown") == 1

    def test_unfinished_tasks_do_not_pile_up(self) -> None:
        m = TaskMetrics(max_running=2)
        for i in range(5):
            _send(m, "task-received", uuid=f"id-{i}")
        assert len(m._names) == 2

        _send(m, "task-succeeded", uuid="id-4", runtime=0.1)
        _send(m, "task-revoked", uuid="id-3")
        assert len(m._names) == 0
        assert _count(m, "succeeded") == 1

    def test_a_heartbeat_only_updates_the_last_event_time(self) -> None:
        m = TaskMetrics()
        m.handle({"type": "worker-heartbeat", "hostname": "celery@x"})

        name = "setu_celery_last_event_timestamp_seconds"
        assert (m.registry.get_sample_value(name) or 0) > 0
        assert _count(m, "succeeded", task="unknown") is None


class TestListen:
    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (TimeoutError(), "no task events"),
            (redis.exceptions.ConnectionError("gone"), "connection to the broker lost"),
        ],
    )
    def test_returns_so_the_caller_can_connect_again(
        self,
        error: Exception,
        message: str,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def broken(*_: Any, **__: Any) -> None:
            raise error

        receiver = SimpleNamespace(capture=broken)
        fake = SimpleNamespace(
            connection_for_read=app.connection_for_read,
            events=SimpleNamespace(Receiver=lambda *_, **__: receiver),
        )

        with caplog.at_level("WARNING", logger=task_metrics.__name__):
            task_metrics.listen(fake, TaskMetrics())

        assert message in caplog.text
