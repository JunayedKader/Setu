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

logger = logging.getLogger(__name__)

_done = False


def endpoint() -> str:
    return os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()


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
    from opentelemetry.instrumentation.django import DjangoInstrumentor
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
    from opentelemetry.instrumentation.redis import RedisInstrumentor
    from opentelemetry.instrumentation.urllib import URLLibInstrumentor
    from opentelemetry.sdk.resources import SERVICE_NAME, Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    service = os.environ.get("OTEL_SERVICE_NAME") or default_service_name
    # Resource.create() also merges OTEL_RESOURCE_ATTRIBUTES (e.g. deployment.environment).
    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: service}))
    # The exporter reads OTEL_EXPORTER_OTLP_ENDPOINT itself and adds /v1/traces.
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)

    # DjangoInstrumentor adds its middleware to settings.MIDDLEWARE, so it must run before Django
    # builds the WSGI handler (config/wsgi.py calls setup() first). Probe paths are skipped:
    # they'd be most of the spans and tell us nothing.
    DjangoInstrumentor().instrument(excluded_urls="healthz,readyz,metrics")
    # No SQL commenter: it would change every query's text (and Postgres' statement stats).
    PsycopgInstrumentor().instrument(enable_commenter=False)
    RedisInstrumentor().instrument()
    CeleryInstrumentor().instrument()  # type: ignore[no-untyped-call]  # untyped upstream
    URLLibInstrumentor().instrument()
    logger.info("tracing on", extra={"service": service, "otlp_endpoint": endpoint()})
    return True
