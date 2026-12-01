"""GET /metrics for Prometheus (SPEC §4: latency, error rate, orders, payment failures, queues).

Two kinds of metric:

- Per request, from django-prometheus's middleware: `django_http_requests_latency_seconds_*`,
  `django_http_responses_total_by_status_*` and friends (latency and error rate). Gunicorn runs
  several worker processes, each counting its own requests. With PROMETHEUS_MULTIPROC_DIR set
  (gunicorn.conf.py does), every worker writes its numbers to files there and this view adds
  them up, so one scrape covers the whole pod rather than whichever worker answered.

- Business metrics, read from the database and Redis when Prometheus scrapes:
    setu_orders_created_total{payment_method}   orders ever placed
    setu_payment_failures_total{provider}       attempts a provider reported failed
    setu_celery_queue_depth{queue}              tasks waiting in the broker
  Read at scrape time rather than counted in code, because the work happens in different
  containers (web, worker) and a code counter would reset on every restart; the database has the
  true number. Two small GROUP BY queries and one LLEN per scrape (every 15 to 30 s).

Who may read it: not the public. nginx (and the gateway on Kubernetes) never forwards /metrics;
as a second guard this view refuses any request that came through a proxy (it has
X-Forwarded-For). Prometheus scrapes the pod directly. Phase 17's NetworkPolicies close the rest.
"""

import logging
import os
from collections.abc import Iterator

import redis
from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, CollectorRegistry, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric
from prometheus_client.multiprocess import MultiProcessCollector
from prometheus_client.registry import Collector

from apps.orders import selectors as orders_selectors
from apps.payments import selectors as payments_selectors

logger = logging.getLogger(__name__)


def celery_queue_names() -> list[str]:
    return [settings.CELERY_TASK_DEFAULT_QUEUE]


class BusinessCollector(Collector):
    """Yields the business metrics. A failing source is logged and left out of this scrape."""

    def collect(self) -> Iterator[Metric]:
        try:
            orders = orders_selectors.order_counts_by_payment_method()
            failures = payments_selectors.failure_counts_by_provider()
        except Exception:
            logger.exception("metrics: database read failed")
        else:
            m = CounterMetricFamily(
                "setu_orders_created", "Orders placed, ever.", labels=["payment_method"]
            )
            for method, n in sorted(orders.items()):
                m.add_metric([method], n)
            yield m
            f = CounterMetricFamily(
                "setu_payment_failures",
                "Payment attempts the provider reported failed, ever.",
                labels=["provider"],
            )
            for provider, n in sorted(failures.items()):
                f.add_metric([provider], n)
            yield f

        try:
            depths = queue_depths()
        except Exception:
            logger.exception("metrics: broker read failed")
        else:
            q = GaugeMetricFamily(
                "setu_celery_queue_depth", "Tasks waiting in the broker.", labels=["queue"]
            )
            for name, n in depths.items():
                q.add_metric([name], n)
            yield q


def queue_depths() -> dict[str, int]:
    """Celery's Redis transport keeps each queue as a Redis list named after the queue."""
    timeout = settings.READINESS_TIMEOUT_SECONDS
    client = redis.Redis.from_url(
        settings.CELERY_BROKER_URL, socket_connect_timeout=timeout, socket_timeout=timeout
    )
    try:
        return {name: int(client.llen(name)) for name in celery_queue_names()}
    finally:
        client.close()


def _process_registry() -> CollectorRegistry:
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        MultiProcessCollector(registry)  # type: ignore[no-untyped-call]  # untyped upstream
        return registry
    return REGISTRY  # one process (tests, `manage.py runserver`): its own metrics


@never_cache
@require_GET
def metrics(request: HttpRequest) -> HttpResponse:
    if "HTTP_X_FORWARDED_FOR" in request.META:
        raise Http404  # came through nginx or the gateway: not for the public
    business = CollectorRegistry()
    business.register(BusinessCollector())
    body = generate_latest(_process_registry()) + generate_latest(business)
    return HttpResponse(body, content_type=CONTENT_TYPE_LATEST)
