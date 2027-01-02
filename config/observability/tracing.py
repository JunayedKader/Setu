"""OpenTelemetry tracing (SPEC §4: "OpenTelemetry traces").

Off unless OTEL_EXPORTER_OTLP_ENDPOINT is set: then nothing is instrumented and nothing is sent,
which is what tests and a plain `make up` get. To see traces locally, start Jaeger
(`docker compose --profile tracing up -d jaeger`) and set the endpoint to http://jaeger:4318
(.env.example). Phase 16 points it at Tempo instead; the app doesn't change.

What gets spans: every Django request; every SQL query (psycopg); Redis calls (cache, rate
limits); Celery publish and run, linked across processes, so one checkout shows the request, its
queries, and the email task the worker ran later; outgoing urllib calls (the payment providers).

When it starts: after the process forks, never before. The batch exporter uses a background
thread, and threads don't survive fork(). So Gunicorn workers call setup() from config/wsgi.py
(each worker imports the app itself; we don't use --preload) and Celery's prefork children from
`worker_process_init` (config/celery.py).

Sampling, resource attributes and the like come from the standard OTEL_* variables, which the
SDK reads itself (e.g. OTEL_TRACES_SAMPLER=parentbased_traceidratio, OTEL_TRACES_SAMPLER_ARG=0.1).
"""

import logging
import os
from typing import TYPE_CHECKING
from urllib.request import Request

from config.observability.redact import hide_secret_links, without_query

if TYPE_CHECKING:
    from django.http import HttpRequest
    from opentelemetry.trace import Span, TracerProvider

logger = logging.getLogger(__name__)

_done = False


def endpoint() -> str:
    return os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()


def _hide_in_request(span: "Span", request: "HttpRequest") -> None:
    # The library records the whole address. Keep the path, without secret links or the query.
    span.set_attribute("http.target", hide_secret_links(request.path))
    # Behind some web servers it also fills http.url (Gunicorn: no; Django's test client: yes).
    url = (getattr(span, "attributes", None) or {}).get("http.url")
    if url:
        span.set_attribute("http.url", hide_secret_links(without_query(str(url))))


def _hide_in_outgoing_call(span: "Span", request: Request) -> None:
    span.set_attribute("http.url", without_query(request.full_url))


def instrument_http(provider: "TracerProvider") -> None:
    """Trace incoming requests and outgoing calls, without the secrets in their addresses."""
    from opentelemetry.instrumentation.django import DjangoInstrumentor
    from opentelemetry.instrumentation.urllib import URLLibInstrumentor

    # DjangoInstrumentor adds its middleware to settings.MIDDLEWARE, so it must run before Django
    # builds the WSGI handler (config/wsgi.py calls setup() first). Probe paths are skipped:
    # they'd be most of the spans and tell us nothing.
    DjangoInstrumentor().instrument(
        tracer_provider=provider,
        excluded_urls="healthz,readyz,metrics",
        request_hook=_hide_in_request,
    )
    URLLibInstrumentor().instrument(tracer_provider=provider, request_hook=_hide_in_outgoing_call)


def setup(default_service_name: str) -> bool:
    """Instrument this process and start exporting. Returns False (and does nothing) when off.

    Safe to call more than once; only the first call does anything.
    """
    global _done
    if _done or not endpoint():
        return False
    _done = True

    # Imported here so a process with tracing off never loads the SDK or the instrumentations.
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.celery import CeleryInstrumentor
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
    from opentelemetry.instrumentation.redis import RedisInstrumentor
    from opentelemetry.sdk.resources import SERVICE_NAME, Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    service = os.environ.get("OTEL_SERVICE_NAME") or default_service_name
    # Resource.create() also merges OTEL_RESOURCE_ATTRIBUTES (e.g. deployment.environment).
    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: service}))
    # The exporter reads OTEL_EXPORTER_OTLP_ENDPOINT itself and adds /v1/traces.
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)

    instrument_http(provider)
    # No SQL commenter: it would change every query's text (and Postgres' statement stats).
    PsycopgInstrumentor().instrument(enable_commenter=False)
    RedisInstrumentor().instrument()
    CeleryInstrumentor().instrument()  # type: ignore[no-untyped-call]  # untyped upstream
    logger.info("tracing on", extra={"service": service, "otlp_endpoint": endpoint()})
    return True
