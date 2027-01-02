"""Secret links and passwords in addresses never reach the logs or the traces (Phase 16)."""

import json
import logging
import re
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import quote

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.urls import URLPattern, URLResolver, get_resolver
from opentelemetry.instrumentation.django import DjangoInstrumentor
from opentelemetry.instrumentation.urllib import URLLibInstrumentor
from opentelemetry.instrumentation.utils import is_instrumentation_enabled
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from config.observability import tracing
from config.observability.logging import JsonFormatter
from config.observability.middleware import QUIET_PATHS, RequestIdMiddleware
from config.observability.redact import hide_secret_links, without_query

SECRET = "MTI:1abc-DEF_9"


def _leaks(text: str) -> bool:
    # In a web address the ":" may be written as %3A.
    return SECRET in text or quote(SECRET) in text


def _routes(resolver: URLResolver, prefix: str = "/") -> Iterator[str]:
    for entry in resolver.url_patterns:
        route = prefix + str(entry.pattern)
        if isinstance(entry, URLPattern):
            yield route
        else:
            yield from _routes(entry, route)


class TestHideSecretLinks:
    def test_every_route_with_a_token_is_covered(self) -> None:
        """Added a link with a <token>? Add it to _SECRET_LINK in redact.py."""
        routes = [r for r in _routes(get_resolver()) if re.search(r"<(\w+:)?\w*token>", r)]
        assert len(routes) >= 4

        for route in routes:
            path = re.sub(r"<(\w+:)?\w*token>", SECRET, route)
            path = re.sub(r"<[^>]+>", "MTI", path)
            assert SECRET in path
            assert not _leaks(hide_secret_links(path)), route
            assert not _leaks(hide_secret_links(quote(path))), route

    def test_the_rest_of_the_path_stays(self) -> None:
        assert hide_secret_links(f"/orders/link/{SECRET}/cancel/") == "/orders/link/***/cancel/"

    @pytest.mark.parametrize(
        "path",
        [
            "/accounts/verify/resend/",
            "/accounts/password-reset/",
            "/accounts/password-reset/sent/",
            "/orders/SETU-2027-000001/",
            "/products/setu-demo-phone/",
        ],
    )
    def test_ordinary_pages_are_unchanged(self, path: str) -> None:
        assert hide_secret_links(path) == path


class TestWithoutQuery:
    def test_drops_query_and_login(self) -> None:
        url = "https://user:pw@pay.example.com:444/validate?store_passwd=hunter2#x"
        assert without_query(url) == "https://pay.example.com:444/validate"


def _format(msg: str, *, name: str = "setu.test", **extra: object) -> str:
    record = logging.LogRecord(name, logging.INFO, __file__, 1, msg, (), None)
    vars(record).update(extra)
    return JsonFormatter().format(record)


class TestLogs:
    def test_hidden_in_the_message_and_in_extras(self) -> None:
        line = _format(f"Not Found: /orders/link/{SECRET}/", path=f"/accounts/verify/{SECRET}/")

        assert not _leaks(line)
        parsed = json.loads(line)
        assert parsed["msg"] == "Not Found: /orders/link/***/"
        assert parsed["path"] == "/accounts/verify/***/"

    def test_printed_emails_keep_their_link(self) -> None:
        # Staging has no mail server: the worker's log is where the link is read.
        line = _format(f"https://x/accounts/verify/{SECRET}/", name="celery.redirected")
        assert SECRET in line

    @pytest.mark.django_db
    @pytest.mark.parametrize("path", ["/accounts/verify/{}/", "/orders/link/{}/", "/nope/?q={}"])
    def test_a_real_request_logs_no_secret(
        self, client: Client, caplog: pytest.LogCaptureFixture, path: str
    ) -> None:
        caplog.set_level(logging.INFO)
        client.get(path.format(SECRET))

        lines = [JsonFormatter().format(r) for r in caplog.records]
        # Both our access line and Django's own "Not Found"/"Bad Request" line are there.
        assert {"setu.request", "django.request"} <= {r.name for r in caplog.records}
        assert not [line for line in lines if _leaks(line)]


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracing.instrument_http(provider)
    try:
        yield exporter
    finally:
        DjangoInstrumentor().uninstrument()
        URLLibInstrumentor().uninstrument()


class TestTraces:
    @pytest.mark.django_db
    @pytest.mark.parametrize("path", ["/accounts/verify/{}/", "/orders/link/{}/", "/nope/?q={}"])
    def test_a_real_request_traces_no_secret(self, spans: InMemorySpanExporter, path: str) -> None:
        Client().get(path.format(SECRET))

        [span] = spans.get_finished_spans()
        assert not _leaks(span.to_json())
        # The address is still there, just without the secret.
        assert dict(span.attributes or {})["http.target"] == path.split("?")[0].format("***")

    def test_an_outgoing_call_traces_no_password(self, spans: InMemorySpanExporter) -> None:
        class Reply(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None: ...

        server = HTTPServer(("127.0.0.1", 0), Reply)
        threading.Thread(target=server.handle_request, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}/validate"
        try:
            urllib.request.urlopen(f"{base}?store_passwd=hunter2", timeout=5).close()  # noqa: S310 — our own test server
        finally:
            server.server_close()

        [span] = spans.get_finished_spans()
        assert "hunter2" not in span.to_json()
        assert dict(span.attributes or {})["http.url"] == base

    @pytest.mark.parametrize(
        ("path", "traced"), [*((p, False) for p in sorted(QUIET_PATHS)), ("/", True)]
    )
    def test_probes_switch_tracing_off_for_what_they_call(self, path: str, traced: bool) -> None:
        seen: list[bool] = []

        def view(request: HttpRequest) -> HttpResponse:
            seen.append(is_instrumentation_enabled())
            return HttpResponse()

        RequestIdMiddleware(view)(RequestFactory().get(path))

        assert seen == [traced]
        assert is_instrumentation_enabled()
