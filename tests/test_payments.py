"""payments: an order is paid only by a verified server-side webhook (PAY-3 … PAY-6)."""

import json
from typing import Any

import pytest
from django.test import Client
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.orders.models import Order
from apps.payments import services
from apps.payments.models import Payment, PaymentEvent
from apps.payments.providers import fake
from tests import factories as f

pytestmark = pytest.mark.django_db


@pytest.fixture
def payment() -> Payment:
    order = f.OrderFactory.create()
    f.StockReservationFactory.create(order=order)
    return f.PaymentFactory.create(order=order)


def _payload(payment: Payment, **overrides: Any) -> dict[str, Any]:
    return {
        "event_id": "evt-1",
        "txn_id": payment.provider_txn_id,
        "amount_paisa": payment.amount_paisa,
        "status": "succeeded",
        **overrides,
    }


def _handle(payload: dict[str, Any], signature: str | None = None) -> services.WebhookOutcome:
    sig = fake.sign(payload) if signature is None else signature
    return services.handle_webhook(provider="fake", payload=payload, signature=sig)


def _status(payment: Payment) -> tuple[str, str]:
    payment.refresh_from_db()
    payment.order.refresh_from_db()
    return payment.status, payment.order.status


class TestHandleWebhook:
    def test_verified_success_marks_paid(self, payment: Payment) -> None:
        assert _handle(_payload(payment)) is services.WebhookOutcome.PROCESSED

        assert _status(payment) == ("succeeded", "paid")
        assert payment.events.get().signature_valid

    def test_replayed_webhook_changes_nothing(self, payment: Payment) -> None:
        payload = _payload(payment)
        _handle(payload)

        assert _handle(payload) is services.WebhookOutcome.DUPLICATE

        assert payment.order.status_events.filter(to_status="paid").count() == 1
        assert PaymentEvent.objects.count() == 1

    def test_bad_signature_is_rejected_and_logged(self, payment: Payment) -> None:
        outcome = _handle(_payload(payment), signature="0" * 64)

        assert outcome is services.WebhookOutcome.REJECTED
        assert _status(payment) == ("pending", "pending_payment")
        event = PaymentEvent.objects.get()
        assert event.signature_valid is False

    def test_tampered_amount_breaks_the_signature(self, payment: Payment) -> None:
        payload = _payload(payment)
        signature = fake.sign(payload)
        payload["amount_paisa"] = 1

        assert _handle(payload, signature) is services.WebhookOutcome.REJECTED

    def test_amount_mismatch_is_not_marked_paid(self, payment: Payment) -> None:
        payload = _payload(payment, amount_paisa=payment.amount_paisa - 1)

        assert _handle(payload) is services.WebhookOutcome.NEEDS_REVIEW

        # PAY-6: never paid; the payment waits for staff (the provider may hold the money) and
        # the order is flagged for review.
        assert _status(payment) == ("needs_review", "pending_payment")
        assert payment.order.needs_review
        assert "amount mismatch" in payment.order.review_reason
        assert payment.events.get().signature_valid
        # The provider's retry is a no-op, not a second chance to be applied.
        assert _handle(payload) is services.WebhookOutcome.DUPLICATE

    def test_payment_for_an_order_no_longer_pending_is_refunded_and_flagged(
        self,
        payment: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        Order.objects.filter(pk=payment.order_id).update(status=Order.Status.EXPIRED)

        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            assert _handle(_payload(payment)) is services.WebhookOutcome.NEEDS_REVIEW

        # The order isn't silently revived (its stock may be gone): the money goes back
        # automatically, staff are told, and the audit rows survive.
        assert len(callbacks) == 1
        assert _status(payment) == ("refunded", "expired")
        assert payment.order.needs_review
        assert "refunded" in payment.order.review_reason
        assert payment.events.filter(provider_event_id__startswith="refund:").exists()

    def test_second_successful_payment_for_a_paid_order_is_refunded(
        self,
        payment: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        _handle(_payload(payment))
        second = f.PaymentFactory.create(order=payment.order)

        with django_capture_on_commit_callbacks(execute=True):
            outcome = _handle(_payload(second, event_id="evt-2"))

        assert outcome is services.WebhookOutcome.NEEDS_REVIEW
        assert _status(payment) == ("succeeded", "paid")
        assert _status(second) == ("refunded", "paid")
        assert payment.order.status_events.filter(to_status="paid").count() == 1

    def test_success_after_a_failure_on_the_same_page_still_pays(self, payment: Payment) -> None:
        _handle(_payload(payment, status="failed"))

        assert _handle(_payload(payment, event_id="evt-2")) is services.WebhookOutcome.PROCESSED

        assert _status(payment) == ("succeeded", "paid")

    def test_failure_records_when_and_keeps_it_after_a_later_success(
        self, payment: Payment
    ) -> None:
        # Phase 11: failed_at feeds setu_payment_failures_total, which must never go down.
        _handle(_payload(payment, status="failed"))
        payment.refresh_from_db()
        first = payment.failed_at
        assert first is not None

        _handle(_payload(payment, event_id="evt-2"))

        payment.refresh_from_db()
        assert payment.status == "succeeded"
        assert payment.failed_at == first

    def test_success_leaves_failed_at_empty(self, payment: Payment) -> None:
        _handle(_payload(payment))

        payment.refresh_from_db()
        assert payment.failed_at is None

    def test_failure_never_undoes_a_success(self, payment: Payment) -> None:
        _handle(_payload(payment))

        outcome = _handle(_payload(payment, event_id="evt-2", status="failed"))

        assert outcome is services.WebhookOutcome.DUPLICATE
        assert _status(payment) == ("succeeded", "paid")

    def test_overlong_event_id_is_rejected_not_crashed(self, payment: Payment) -> None:
        assert _handle(_payload(payment, event_id="e" * 101)) is services.WebhookOutcome.REJECTED
        assert _status(payment) == ("pending", "pending_payment")

    def test_failed_payment_leaves_order_pending(self, payment: Payment) -> None:
        assert _handle(_payload(payment, status="failed")) is services.WebhookOutcome.PROCESSED

        assert _status(payment) == ("failed", "pending_payment")

    def test_unknown_transaction_is_rejected(self, payment: Payment) -> None:
        assert _handle(_payload(payment, txn_id="nope")) is services.WebhookOutcome.REJECTED

    def test_no_secret_configured_rejects_everything(self, payment: Payment, settings: Any) -> None:
        payload = _payload(payment)
        signature = fake.sign(payload)
        settings.FAKE_PAYMENT_WEBHOOK_SECRET = ""

        assert _handle(payload, signature) is services.WebhookOutcome.REJECTED

    def test_secrets_are_stripped_from_the_audit_log(self, payment: Payment) -> None:
        _handle(_payload(payment, store_passwd="hunter2", api_key="k"))

        stored = PaymentEvent.objects.get().payload
        assert stored["store_passwd"] == "[redacted]"
        assert stored["api_key"] == "[redacted]"
        assert stored["txn_id"] == payment.provider_txn_id

    def test_redaction_reaches_nested_values(self) -> None:
        redacted = services._redact(
            {"outer": {"store_passwd": "x", "ok": 1}, "list": [{"verify_sign": "s"}]}
        )

        assert redacted == {
            "outer": {"store_passwd": "[redacted]", "ok": 1},
            "list": [{"verify_sign": "[redacted]"}],
        }


class TestWebhookEndpoint:
    def _post(self, client: Client, payload: dict[str, Any], signature: str) -> Any:
        return client.post(
            "/payments/webhook/fake/",
            data=json.dumps(payload),
            content_type="application/json",
            headers={"X-Setu-Signature": signature},
        )

    def test_valid_webhook_returns_200(self, client: Client, payment: Payment) -> None:
        payload = _payload(payment)

        response = self._post(client, payload, fake.sign(payload))

        assert response.status_code == 200
        assert _status(payment)[1] == "paid"

    def test_needs_review_returns_200_so_the_provider_stops_retrying(
        self, client: Client, payment: Payment
    ) -> None:
        payload = _payload(payment, amount_paisa=1)

        response = self._post(client, payload, fake.sign(payload))

        assert response.status_code == 200
        assert response.json() == {"status": "needs_review"}

    def test_bad_signature_returns_400(self, client: Client, payment: Payment) -> None:
        response = self._post(client, _payload(payment), "bad")

        assert response.status_code == 400

    def test_malformed_body_returns_400(self, client: Client) -> None:
        response = client.post(
            "/payments/webhook/fake/", data="not json", content_type="application/json"
        )

        assert response.status_code == 400

    def test_unknown_provider_is_404(self, client: Client) -> None:
        assert client.post("/payments/webhook/nope/", data={}).status_code == 404


class TestBrowserRedirect:
    def test_return_page_never_marks_paid(self, client: Client, payment: Payment) -> None:
        response = client.get(f"/payments/return/{payment.provider_txn_id}/")

        assert response.status_code == 200
        assert b"Confirming your payment" in response.content
        assert _status(payment) == ("pending", "pending_payment")

    def test_pay_click_only_enqueues_the_webhook(
        self,
        client: Client,
        payment: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        # Without running the on-commit callback (the Celery task), nothing is paid yet.
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            client.post(f"/payments/fake/pay/{payment.provider_txn_id}/", {"outcome": "succeed"})

        assert len(callbacks) == 1
        assert _status(payment) == ("pending", "pending_payment")
        assert Order.objects.get(pk=payment.order_id).status == "pending_payment"
