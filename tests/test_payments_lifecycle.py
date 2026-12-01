"""payments: starting, retrying, refunding (PAY-8) and reconciling (PAY-7) payments."""

from datetime import timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.orders import services as orders_services
from apps.orders.models import Order
from apps.payments import services, tasks
from apps.payments.models import Payment, PaymentEvent
from apps.payments.providers import fake
from apps.payments.providers.base import CheckoutSession, ProviderError, VerifiedEvent
from tests import factories as f

pytestmark = pytest.mark.django_db


@pytest.fixture
def payment() -> Payment:
    order = f.OrderFactory.create()
    f.StockReservationFactory.create(order=order)
    return f.PaymentFactory.create(order=order)


def _handle(payment: Payment, **overrides: Any) -> services.WebhookOutcome:
    payload = {
        "event_id": "evt-1",
        "txn_id": payment.provider_txn_id,
        "amount_paisa": payment.amount_paisa,
        "status": "succeeded",
        **overrides,
    }
    return services.handle_webhook(provider="fake", payload=payload, signature=fake.sign(payload))


def _status(payment: Payment) -> tuple[str, str]:
    payment.refresh_from_db()
    payment.order.refresh_from_db()
    return payment.status, payment.order.status


def _provider_down(self: Any, *args: Any, **kwargs: Any) -> Any:
    raise ProviderError("down")


class TestStartPayment:
    def test_uses_the_configured_provider_with_absolute_urls(
        self, settings: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        order = f.OrderFactory.create()
        seen: list[Any] = []

        def create_session(self: Any, request: Any) -> CheckoutSession:
            seen.append(request)
            return CheckoutSession(redirect_url="/somewhere/")

        monkeypatch.setattr(fake.FakeProvider, "create_session", create_session)
        settings.SITE_URL = "https://shop.example"

        assert services.start_payment(order_id=order.pk) == "/somewhere/"

        payment = Payment.objects.get()
        assert (payment.provider, payment.status) == ("fake", "pending")
        request = seen[0]
        assert request.amount_paisa == order.total_paisa
        txn = payment.provider_txn_id
        assert request.return_url == f"https://shop.example/payments/return/{txn}/"
        assert request.notify_url == "https://shop.example/payments/webhook/fake/"
        assert (request.customer_name, request.district) == ("Rahim", "Dhaka")

    def test_provider_error_becomes_payment_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(fake.FakeProvider, "create_session", _provider_down)

        with pytest.raises(services.PaymentUnavailable):
            services.start_payment(order_id=f.OrderFactory.create().pk)

    def test_cod_is_not_an_online_provider(self) -> None:
        with pytest.raises(ValueError, match="not an online payment provider"):
            services.start_payment(order_id=f.OrderFactory.create().pk, provider="cod")

    def test_record_cod_payment(self) -> None:
        order = f.OrderFactory.create(
            status=Order.Status.PENDING_CONFIRMATION, payment_method=Order.PaymentMethod.COD
        )

        services.record_cod_payment(order_id=order.pk)

        payment = Payment.objects.get()
        assert (payment.provider, payment.status) == ("cod", "pending")
        assert payment.amount_paisa == order.total_paisa


class TestRetry:
    def test_failed_payment_can_be_retried_while_the_order_is_pending(
        self, client: Client, payment: Payment
    ) -> None:
        _handle(payment, status="failed")

        response = client.post(f"/payments/retry/{payment.provider_txn_id}/")

        new = Payment.objects.exclude(pk=payment.pk).get()
        assert (new.status, new.order_id) == ("pending", payment.order_id)
        assert response["Location"] == f"/payments/fake/pay/{new.provider_txn_id}/"

    def test_return_page_offers_retry_only_while_payable(
        self, client: Client, payment: Payment
    ) -> None:
        url = f"/payments/return/{payment.provider_txn_id}/"
        _handle(payment, status="failed")
        assert b"Try again" in client.get(url).content

        Order.objects.filter(pk=payment.order_id).update(status=Order.Status.EXPIRED)

        assert b"Try again" not in client.get(url).content

    def test_retry_for_an_order_no_longer_pending_is_refused(
        self, client: Client, payment: Payment
    ) -> None:
        Order.objects.filter(pk=payment.order_id).update(status=Order.Status.EXPIRED)

        response = client.post(f"/payments/retry/{payment.provider_txn_id}/", follow=True)

        assert Payment.objects.count() == 1
        assert b"can no longer be paid" in response.content

    def test_retry_of_a_succeeded_payment_is_refused(self, payment: Payment) -> None:
        _handle(payment)

        with pytest.raises(services.CannotRetry):
            services.retry_payment(txn_id=payment.provider_txn_id)

    def test_provider_down_on_retry_shows_a_message_and_creates_nothing(
        self, client: Client, payment: Payment, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _handle(payment, status="failed")
        monkeypatch.setattr(fake.FakeProvider, "create_session", _provider_down)

        response = client.post(f"/payments/retry/{payment.provider_txn_id}/", follow=True)

        assert Payment.objects.count() == 1
        assert b"couldn&#x27;t reach the payment provider" in response.content

    def test_retry_requires_csrf(self, payment: Payment) -> None:
        csrf_client = Client(enforce_csrf_checks=True)

        response = csrf_client.post(f"/payments/retry/{payment.provider_txn_id}/")

        assert response.status_code == 403


class TestReturnPage:
    def test_provider_post_back_redirects_to_get_and_changes_nothing(
        self, payment: Payment
    ) -> None:
        # SSLCommerz posts the browser back cross-site, without a CSRF token (PAY-3).
        csrf_client = Client(enforce_csrf_checks=True)
        url = f"/payments/return/{payment.provider_txn_id}/"

        response = csrf_client.post(url, {"status": "VALID", "amount": "1"})

        assert (response.status_code, response["Location"]) == (302, url)
        assert _status(payment) == ("pending", "pending_payment")
        assert not PaymentEvent.objects.exists()


class TestRefund:
    @pytest.fixture
    def paid(self, payment: Payment) -> Payment:
        _handle(payment)
        return payment

    def test_cancel_and_refund_a_paid_order(
        self,
        paid: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        reservation = paid.order.stock_reservations.get()
        stock_before = reservation.variant.stock

        with django_capture_on_commit_callbacks(execute=True):
            count = services.cancel_order(
                order_id=paid.order_id, actor="staff@example.com", reason="customer asked"
            )

        assert count == 1
        assert _status(paid) == ("refunded", "cancelled")
        reservation.refresh_from_db()
        reservation.variant.refresh_from_db()
        assert reservation.status == "released"
        assert reservation.variant.stock == stock_before + reservation.quantity  # ORD-5
        event = paid.order.status_events.get(to_status="cancelled")
        assert (event.from_status, event.actor) == ("paid", "staff@example.com")
        refund_event = paid.events.get(provider_event_id__startswith="refund:")
        assert refund_event.payload["reason"] == "order cancelled: customer asked"

    def test_refund_runs_after_commit_not_in_the_request(
        self,
        paid: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            services.cancel_order(order_id=paid.order_id, actor="staff", reason="x")

        # The refund task, and the "cancelled" email (NTF-1): both wait for the commit.
        assert len(callbacks) == 2
        assert _status(paid) == ("succeeded", "cancelled")

    def test_cancelling_an_unpaid_order_closes_its_payment_and_refunds_nothing(
        self, payment: Payment
    ) -> None:
        assert services.cancel_order(order_id=payment.order_id, actor="staff", reason="x") == 0

        assert _status(payment) == ("cancelled", "cancelled")

    def test_shipped_orders_cannot_be_cancelled(self, paid: Payment) -> None:
        Order.objects.filter(pk=paid.order_id).update(status=Order.Status.SHIPPED)

        with pytest.raises(orders_services.InvalidTransition):
            services.cancel_order(order_id=paid.order_id, actor="staff", reason="x")

        assert _status(paid) == ("succeeded", "shipped")

    def test_refund_twice_refunds_once(self, paid: Payment) -> None:
        assert services.refund(payment_id=paid.pk, reason="x") is True
        assert services.refund(payment_id=paid.pk, reason="x") is False

        assert paid.events.filter(provider_event_id__startswith="refund:").count() == 1

    def test_provider_error_changes_nothing(
        self, paid: Payment, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(fake.FakeProvider, "refund", _provider_down)

        with pytest.raises(ProviderError):
            services.refund(payment_id=paid.pk, reason="x")

        assert _status(paid)[0] == "succeeded"
        assert not paid.events.filter(provider_event_id__startswith="refund:").exists()

    def test_task_flags_the_order_when_it_gives_up(
        self, paid: Payment, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(fake.FakeProvider, "refund", _provider_down)
        monkeypatch.setattr(tasks, "REFUND_MAX_RETRIES", 0)  # the first attempt is the last

        assert tasks.refund_payment.run(paid.pk, "x") is False

        assert _status(paid)[0] == "succeeded"
        assert paid.order.needs_review
        assert "refund of payment" in paid.order.review_reason

    def test_cod_payments_cannot_be_refunded_online(self) -> None:
        payment = f.PaymentFactory.create(provider="cod", status=Payment.Status.SUCCEEDED)

        assert tasks.refund_payment.run(payment.pk, "x") is False

        payment.order.refresh_from_db()
        assert payment.order.needs_review

    def test_staff_cancel_refunds_paid_orders(
        self,
        paid: Payment,
        admin_client: Client,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        # Phase 9: the admin's "cancel" action moved to the fulfilment view.
        shipped = f.OrderFactory.create(status=Order.Status.SHIPPED)

        with django_capture_on_commit_callbacks(execute=True):
            response = admin_client.post(
                f"/staff/orders/{paid.order.number}/cancel/",
                {"cancel-reason": "customer asked"},
                follow=True,
            )
            refused = admin_client.post(
                f"/staff/orders/{shipped.number}/cancel/",
                {"cancel-reason": "customer asked"},
                follow=True,
            )

        assert _status(paid) == ("refunded", "cancelled")
        shipped.refresh_from_db()
        assert shipped.status == "shipped"
        assert "a paid order is being refunded" in response.content.decode()
        assert "isn&#x27;t possible any more" in refused.content.decode()


class TestReconciliation:
    def _age(self, payment: Payment, minutes: int) -> None:
        Payment.objects.filter(pk=payment.pk).update(
            created_at=timezone.now() - timedelta(minutes=minutes)
        )

    def _provider_says_paid(self, monkeypatch: pytest.MonkeyPatch, payment: Payment) -> None:
        def query(self: Any, txn_id: str) -> VerifiedEvent | None:
            if txn_id != payment.provider_txn_id:
                return None
            return VerifiedEvent(
                event_id=f"val-{txn_id}",
                txn_id=txn_id,
                amount_paisa=payment.amount_paisa,
                succeeded=True,
            )

        monkeypatch.setattr(fake.FakeProvider, "query", query)

    def test_lost_ipn_is_found_by_querying_the_provider(
        self, payment: Payment, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._age(payment, 6)
        self._provider_says_paid(monkeypatch, payment)

        assert services.reconcile_payments() == 1

        assert _status(payment) == ("succeeded", "paid")
        assert payment.events.get().payload["source"] == "reconciliation"
        assert services.reconcile_payments() == 0  # nothing left to fix

    def test_payments_younger_than_five_minutes_are_left_alone(
        self, payment: Payment, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._age(payment, 4)
        self._provider_says_paid(monkeypatch, payment)

        assert services.reconcile_payments() == 0
        assert _status(payment) == ("pending", "pending_payment")

    def test_still_open_payment_of_a_pending_order_stays_pending(self, payment: Payment) -> None:
        self._age(payment, 6)

        assert services.reconcile_payments() == 0

        assert _status(payment) == ("pending", "pending_payment")

    def test_open_payment_of_an_expired_order_is_closed(self, payment: Payment) -> None:
        self._age(payment, 20)
        Order.objects.filter(pk=payment.order_id).update(status=Order.Status.EXPIRED)

        assert services.reconcile_payments() == 1

        assert _status(payment) == ("cancelled", "expired")

    def test_payment_completed_after_being_closed_is_refunded(
        self,
        payment: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        self._age(payment, 20)
        Order.objects.filter(pk=payment.order_id).update(status=Order.Status.EXPIRED)
        services.reconcile_payments()

        with django_capture_on_commit_callbacks(execute=True):
            assert _handle(payment) is services.WebhookOutcome.NEEDS_REVIEW

        # Genuine money is never ignored, even after the payment was closed.
        assert _status(payment) == ("refunded", "expired")

    def test_pending_cod_payment_of_a_cancelled_order_is_closed(self) -> None:
        active = f.PaymentFactory.create(
            provider="cod", order__status=Order.Status.PENDING_CONFIRMATION
        )
        cancelled = f.PaymentFactory.create(provider="cod", order__status=Order.Status.CANCELLED)

        assert services.reconcile_payments() == 1

        assert _status(active)[0] == "pending"
        assert _status(cancelled)[0] == "cancelled"

    def test_one_provider_error_does_not_stop_the_others(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = f.PaymentFactory.create()
        second = f.PaymentFactory.create()
        for p in (first, second):
            self._age(p, 6)

        def query(self: Any, txn_id: str) -> VerifiedEvent:
            if txn_id == first.provider_txn_id:
                raise ProviderError("down")
            return VerifiedEvent(
                event_id="val-2", txn_id=txn_id, amount_paisa=second.amount_paisa, succeeded=True
            )

        monkeypatch.setattr(fake.FakeProvider, "query", query)

        assert services.reconcile_payments() == 1
        assert _status(first)[0] == "pending"
        assert _status(second)[0] == "succeeded"

    def test_beat_runs_it_every_ten_minutes(self, settings: Any) -> None:
        entry = settings.CELERY_BEAT_SCHEDULE["reconcile-payments"]

        assert entry == {"task": "apps.payments.tasks.reconcile_payments", "schedule": 600.0}
