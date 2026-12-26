"""Phase 11: /metrics — request metrics from django-prometheus plus the SPEC §4 business metrics."""

import uuid
from collections.abc import Iterator

import pytest
import redis
from django.conf import settings
from django.test import Client
from django.utils import timezone

from apps.orders import selectors as orders_selectors
from apps.orders.models import Order
from config.observability import metrics
from tests import factories as f

pytestmark = pytest.mark.django_db


def _scrape(client: Client) -> str:
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/plain")
    return response.content.decode()


def _value(body: str, sample: str) -> float:
    for line in body.splitlines():
        if line.startswith(sample + " "):
            return float(line.rsplit(" ", 1)[1])
    raise AssertionError(f"{sample} not in /metrics")


@pytest.fixture
def queue() -> Iterator[str]:
    """A throwaway Redis list standing in for a Celery queue (real Redis; LLEN is read-only)."""
    name = f"setu-test-queue-{uuid.uuid4().hex}"
    client = redis.Redis.from_url(settings.CELERY_BROKER_URL)
    yield name
    client.delete(name)
    client.close()


class TestBusinessMetrics:
    def test_orders_created_by_payment_method(self, client: Client) -> None:
        f.OrderFactory.create_batch(3, payment_method=Order.PaymentMethod.ONLINE)
        f.OrderFactory.create(payment_method=Order.PaymentMethod.COD)

        body = _scrape(client)

        assert _value(body, 'setu_orders_created_total{payment_method="online"}') == 3
        assert _value(body, 'setu_orders_created_total{payment_method="cod"}') == 1
        assert "# TYPE setu_orders_created_total counter" in body

    def test_every_method_and_provider_is_reported_even_at_zero(self, client: Client) -> None:
        body = _scrape(client)

        assert _value(body, 'setu_orders_created_total{payment_method="cod"}') == 0
        assert _value(body, 'setu_payment_failures_total{provider="sslcommerz"}') == 0
        assert 'provider="cod"' not in body  # COD attempts never "fail"

    def test_payment_failures_count_failed_at_and_survive_a_later_success(
        self, client: Client
    ) -> None:
        f.PaymentFactory.create(status="failed", failed_at=timezone.now())
        # Failed first, then paid on the same hosted page: still one failure, never minus one.
        f.PaymentFactory.create(status="succeeded", failed_at=timezone.now())
        f.PaymentFactory.create(status="succeeded")
        f.PaymentFactory.create(provider="sslcommerz", status="failed", failed_at=timezone.now())

        body = _scrape(client)

        assert _value(body, 'setu_payment_failures_total{provider="fake"}') == 2
        assert _value(body, 'setu_payment_failures_total{provider="sslcommerz"}') == 1

    def test_queue_depth(self, client: Client, queue: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(metrics, "celery_queue_names", lambda: [queue])
        redis.Redis.from_url(settings.CELERY_BROKER_URL).rpush(queue, "a", "b", "c")

        body = _scrape(client)

        assert _value(body, f'setu_celery_queue_depth{{queue="{queue}"}}') == 3

    def test_the_default_queue_is_measured(self) -> None:
        assert metrics.celery_queue_names() == ["celery"]

    def test_a_broker_outage_leaves_only_that_metric_out(
        self, client: Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def down() -> dict[str, int]:
            raise redis.ConnectionError("down")

        monkeypatch.setattr(metrics, "queue_depths", down)

        body = _scrape(client)

        assert "setu_celery_queue_depth" not in body
        assert "setu_orders_created_total" in body

    def test_a_database_failure_leaves_only_those_out(
        self, client: Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken() -> dict[str, int]:
            raise RuntimeError("db down")

        monkeypatch.setattr(orders_selectors, "order_counts_by_payment_method", broken)

        body = _scrape(client)

        assert "setu_orders_created_total" not in body
        assert "setu_celery_queue_depth" in body


class TestRequestMetrics:
    def test_latency_and_status_counters_from_django_prometheus(self, client: Client) -> None:
        client.get("/healthz")
        client.get("/no-such-page/")

        body = _scrape(client)

        assert "django_http_requests_latency_seconds_by_view_method_bucket" in body
        assert 'django_http_responses_total_by_status_total{status="404"}' in body

    def test_latency_has_a_bucket_at_the_300_ms_target(self, client: Client) -> None:
        # SPEC §4: p95 < 300 ms. Without a bound at 0.3, Prometheus could only guess around it.
        client.get("/healthz")

        body = _scrape(client)

        buckets = [
            line
            for line in body.splitlines()
            if line.startswith("django_http_requests_latency_seconds_by_view_method_bucket")
        ]
        assert any('le="0.3"' in line for line in buckets)


class TestAccess:
    def test_refused_through_a_proxy(self, client: Client) -> None:
        # nginx / the gateway add X-Forwarded-For; Prometheus scraping the pod doesn't.
        response = client.get("/metrics", headers={"X-Forwarded-For": "203.0.113.9"})

        assert response.status_code == 404

    def test_get_only(self, client: Client) -> None:
        assert client.post("/metrics").status_code == 405

    def test_never_cached(self, client: Client) -> None:
        assert "no-cache" in client.get("/metrics")["Cache-Control"]
