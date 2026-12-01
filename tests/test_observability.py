"""Phase 11: JSON logs with request ID, the access log, request ID into Celery tasks, tracing."""

import io
import json
import logging
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from django.test import Client
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from config.observability import celery as celery_obs
from config.observability import context, tracing
from config.observability.logging import ContextFilter, JsonFormatter, logging_config
from tests import factories as f


def _record(msg: str = "hello", args: tuple[Any, ...] = (), **extra: Any) -> logging.LogRecord:
    record = logging.LogRecord("setu.test", logging.INFO, __file__, 1, msg, args, None)
    for key, value in extra.items():
        setattr(record, key, value)
    ContextFilter().filter(record)
    return record


def _json(record: logging.LogRecord) -> dict[str, Any]:
    line = JsonFormatter().format(record)
    assert "\n" not in line  # one object per line, even with a traceback
    parsed: dict[str, Any] = json.loads(line)
    return parsed


class TestJsonFormatter:
    def test_basic_fields(self) -> None:
        out = _json(_record("order %s placed", ("SETU-1",)))

        assert out["msg"] == "order SETU-1 placed"
        assert out["level"] == "INFO"
        assert out["logger"] == "setu.test"
        assert out["ts"].endswith("Z")
        # No request, task or span: those keys are left out rather than empty.
        assert {"request_id", "trace_id", "task_id"}.isdisjoint(out)

    def test_extra_fields_become_keys(self) -> None:
        out = _json(_record(status=200, path="/cart/"))

        assert out["status"] == 200
        assert out["path"] == "/cart/"

    def test_request_id_from_context(self) -> None:
        token = context.request_id.set("abc123def456")
        try:
            out = _json(_record())
        finally:
            context.request_id.reset(token)

        assert out["request_id"] == "abc123def456"

    def test_trace_and_span_ids_from_the_current_span(self) -> None:
        tracer = TracerProvider().get_tracer("test")  # local provider: no global state touched
        with tracer.start_as_current_span("work") as span:
            out = _json(_record())
            ctx = span.get_span_context()

        assert out["trace_id"] == format(ctx.trace_id, "032x")
        assert out["span_id"] == format(ctx.span_id, "016x")

    def test_exception_is_one_field(self) -> None:
        try:
            raise ValueError("boom")
        except ValueError:
            record = logging.LogRecord(
                "x", logging.ERROR, __file__, 1, "failed", None, exc_info=sys.exc_info()
            )
        ContextFilter().filter(record)

        out = _json(record)

        assert "ValueError: boom" in out["exc"]

    def test_celerys_task_arguments_are_never_written(self) -> None:
        # Celery puts the task's kwargs in `data`; an email task's kwargs hold reset links.
        kwargs = {"to": "a@example.com", "context": {"url": "https://x/reset/secret-token/"}}
        out = _json(_record("Task t[1] succeeded", data={"id": "1", "kwargs": str(kwargs)}))

        assert "data" not in out
        assert "secret-token" not in json.dumps(out)

    def test_odd_values_never_break_logging(self) -> None:
        out = _json(_record(thing=object()))

        assert out["thing"].startswith("<object")


class TestLoggingConfig:
    def test_json_by_default(self) -> None:
        cfg = logging_config(log_format="json", level="INFO")
        assert cfg["handlers"]["console"]["formatter"] == "json"
        assert cfg["handlers"]["console"]["filters"] == ["context"]

    def test_text_switch(self) -> None:
        cfg = logging_config(log_format="text", level="DEBUG")
        assert cfg["handlers"]["console"]["formatter"] == "text"
        assert cfg["root"]["level"] == "DEBUG"

    def test_djangos_own_handlers_are_dropped(self) -> None:
        # Otherwise every django.* line would print twice in dev (plain + JSON).
        assert (
            logging_config(log_format="json", level="INFO")["loggers"]["django"]["handlers"] == []
        )


class TestRequestId:
    @pytest.mark.django_db
    def test_every_response_carries_one(self, client: Client) -> None:
        first = client.get("/healthz")["X-Request-ID"]
        second = client.get("/healthz")["X-Request-ID"]

        assert len(first) == 32
        assert first != second

    def test_a_well_formed_incoming_id_is_kept(self, client: Client) -> None:
        response = client.get("/healthz", headers={"X-Request-ID": "nginx-0123456789abcdef"})

        assert response["X-Request-ID"] == "nginx-0123456789abcdef"

    @pytest.mark.parametrize(
        "incoming", ["short", "has space in it", 'quote"injection', "x" * 65, "line\nbreak12"]
    )
    def test_anything_else_is_replaced(self, client: Client, incoming: str) -> None:
        response = client.get("/healthz", headers={"X-Request-ID": incoming})

        assert response["X-Request-ID"] != incoming
        assert len(response["X-Request-ID"]) == 32

    def test_the_context_is_cleared_after_the_request(self, client: Client) -> None:
        client.get("/healthz")

        assert context.request_id.get() is None


@pytest.mark.django_db
class TestAccessLog:
    def _lines(self, caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
        return [r for r in caplog.records if r.name == "setu.request"]

    def test_one_line_per_request_with_the_details(
        self, client: Client, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO, logger="setu.request")
        response = client.get("/no-such-page/")

        [line] = self._lines(caplog)
        assert line.status == 404  # type: ignore[attr-defined]
        assert line.method == "GET"  # type: ignore[attr-defined]
        assert line.path == "/no-such-page/"  # type: ignore[attr-defined]
        assert line.duration_ms >= 0  # type: ignore[attr-defined]
        assert line.user_id is None  # type: ignore[attr-defined]
        assert response.status_code == 404

    def test_the_json_line_carries_the_responses_request_id(self, client: Client) -> None:
        # The real output path: a handler with our filter and formatter, as LOGGING sets up.
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(ContextFilter())
        handler.setFormatter(JsonFormatter())
        logger = logging.getLogger("setu.request")
        logger.addHandler(handler)
        old_level = logger.level
        logger.setLevel(logging.INFO)
        try:
            response = client.get("/no-such-page/")
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)

        line = json.loads(stream.getvalue().strip())
        assert line["request_id"] == response["X-Request-ID"]
        assert line["msg"] == "request"
        assert line["status"] == 404

    def test_logged_in_user_id(self, client: Client, caplog: pytest.LogCaptureFixture) -> None:
        user = f.UserFactory.create()
        client.force_login(user)
        caplog.set_level(logging.INFO, logger="setu.request")

        client.get("/accounts/")

        [line] = self._lines(caplog)
        assert line.user_id == user.pk  # type: ignore[attr-defined]

    @pytest.mark.parametrize("path", ["/healthz", "/metrics"])
    def test_probe_paths_are_not_logged(
        self, client: Client, caplog: pytest.LogCaptureFixture, path: str
    ) -> None:
        caplog.set_level(logging.INFO, logger="setu.request")

        client.get(path)

        assert self._lines(caplog) == []


class TestCeleryRequestId:
    def test_publish_copies_the_request_id_into_the_headers(self) -> None:
        headers: dict[str, Any] = {}
        token = context.request_id.set("req-0123456789")
        try:
            celery_obs.add_request_id(headers=headers)
        finally:
            context.request_id.reset(token)

        assert headers == {celery_obs.HEADER: "req-0123456789"}

    def test_no_request_no_header(self) -> None:
        headers: dict[str, Any] = {}
        celery_obs.add_request_id(headers=headers)
        assert headers == {}

    def test_worker_side_sets_and_clears_the_context(self) -> None:
        task = SimpleNamespace(
            name="apps.notifications.tasks.send_email",
            request=SimpleNamespace(**{celery_obs.HEADER: "req-from-web-1"}),
        )

        celery_obs.enter_task(task_id="t-1", task=task)
        seen = (context.request_id.get(), context.task_id.get(), context.task_name.get())
        celery_obs.leave_task(task_id="t-1")

        assert seen == ("req-from-web-1", "t-1", "apps.notifications.tasks.send_email")
        assert (context.request_id.get(), context.task_id.get()) == (None, None)

    def test_eager_task_keeps_the_callers_request_id(self) -> None:
        # Eager mode (tests) publishes nothing, so there's no header; the caller's ID stays.
        task = SimpleNamespace(name="t", request=SimpleNamespace())
        token = context.request_id.set("req-caller-123")
        try:
            celery_obs.enter_task(task_id="t-2", task=task)
            assert context.request_id.get() == "req-caller-123"
            celery_obs.leave_task(task_id="t-2")
            assert context.request_id.get() == "req-caller-123"
        finally:
            context.request_id.reset(token)

    def test_receivers_are_connected(self) -> None:
        from celery.signals import before_task_publish, task_postrun, task_prerun

        import config.celery  # noqa: F401 — connects the receivers

        assert before_task_publish.has_listeners()
        assert task_prerun.has_listeners()
        assert task_postrun.has_listeners()


class TestTracing:
    def test_off_without_an_endpoint(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)

        assert tracing.setup("setu-test") is False
        # Nothing was installed: the global provider is still the no-op proxy.
        assert not isinstance(trace.get_tracer_provider(), TracerProvider)

    def test_blank_endpoint_is_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "  ")

        assert tracing.setup("setu-test") is False
