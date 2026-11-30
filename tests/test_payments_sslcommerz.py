"""SSLCommerz provider and IPN (PAY-2 … PAY-6), against recorded sandbox-shaped payloads.

No test reaches the network: `gateway` replaces providers.http.request_json and answers by API
path. SPEC §3.7 acceptance: the same IPN twice changes nothing the second time; a bad
signature is rejected and logged.
"""

import hashlib
import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.orders.models import Order
from apps.payments import services
from apps.payments.models import Payment, PaymentEvent
from apps.payments.providers import http, sslcommerz
from apps.payments.providers.base import ProviderError, SessionRequest
from tests import factories as f
from tests.checkout_helpers import place

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).parent / "fixtures" / "sslcommerz"
IPN_URL = "/payments/webhook/sslcommerz/"


def _load(name: str, *, txn_id: str = "", amount: str = "") -> dict[str, Any]:
    """A recorded payload with this test's transaction ID and amount filled in."""
    text = (FIXTURES / name).read_text()
    data: dict[str, Any] = json.loads(text)

    def fill(obj: dict[str, Any]) -> None:
        for key in ("tran_id", "trans_id"):
            if key in obj:
                obj[key] = txn_id
        for key in ("amount", "currency_amount"):
            if key in obj:
                obj[key] = amount
        for value in obj.values():
            if isinstance(value, dict):
                fill(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        fill(item)

    fill(data)
    return data


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()  # noqa: S324 — SSLCommerz's scheme


def _sign(ipn: dict[str, Any], password: str | None = None) -> dict[str, Any]:
    """Sign an IPN the way SSLCommerz does, with the test store's password."""
    keys = ipn["verify_key"].split(",")
    fields = {k: ipn[k] for k in keys}
    fields["store_passwd"] = _md5(password or settings.SSLCOMMERZ_STORE_PASSWORD)
    ipn["verify_sign"] = _md5("&".join(f"{k}={fields[k]}" for k in sorted(fields)))
    return ipn


class FakeGateway:
    """Stands in for SSLCommerz's servers: replies by API path, records every call."""

    def __init__(self) -> None:
        self.replies: dict[str, dict[str, Any] | Exception] = {}
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def __call__(self, method: str, url: str, params: Any) -> dict[str, Any]:
        self.calls.append((method, url, dict(params)))
        path = url.removeprefix(sslcommerz.SANDBOX_URL).removeprefix(sslcommerz.LIVE_URL)
        if path == sslcommerz.MERCHANT_PATH:
            path += "#refund" if "refund_amount" in params else "#query"
        reply = self.replies[path]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def paths(self) -> list[str]:
        return [url for _, url, _ in self.calls]


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> FakeGateway:
    fake = FakeGateway()
    monkeypatch.setattr(http, "request_json", fake)
    return fake


@pytest.fixture
def payment() -> Payment:
    order = f.OrderFactory.create()  # total ৳1,310.00
    f.StockReservationFactory.create(order=order)
    return f.PaymentFactory.create(order=order, provider="sslcommerz")


def _amount(payment: Payment) -> str:
    return sslcommerz.format_taka(payment.amount_paisa)


def _ipn(payment: Payment, **overrides: str) -> dict[str, Any]:
    ipn = _load("ipn_valid.json", txn_id=payment.provider_txn_id, amount=_amount(payment))
    ipn.update(overrides)
    return _sign(ipn)


def _validation_ok(gateway: FakeGateway, payment: Payment, **overrides: str) -> None:
    reply = _load("validation_valid.json", txn_id=payment.provider_txn_id, amount=_amount(payment))
    gateway.replies[sslcommerz.VALIDATION_PATH] = {**reply, **overrides}


def _handle(ipn: dict[str, Any]) -> services.WebhookOutcome:
    """What the Celery task does with an IPN whose signature passed."""
    return services.handle_webhook(provider="sslcommerz", payload=ipn, signature="")


def _status(payment: Payment) -> tuple[str, str]:
    payment.refresh_from_db()
    payment.order.refresh_from_db()
    return payment.status, payment.order.status


class TestMoney:
    @pytest.mark.parametrize(
        ("paisa", "text"), [(131_000, "1310.00"), (5, "0.05"), (12_350, "123.50"), (0, "0.00")]
    )
    def test_format(self, paisa: int, text: str) -> None:
        assert sslcommerz.format_taka(paisa) == text

    @pytest.mark.parametrize(
        ("text", "paisa"),
        [("1310.00", 131_000), ("1310", 131_000), ("1310.5", 131_050), (" 0.05 ", 5)],
    )
    def test_parse(self, text: str, paisa: int) -> None:
        assert sslcommerz.parse_taka(text) == paisa

    @pytest.mark.parametrize("text", ["", "-1.00", "1.005", "1e3", "abc", "1,310.00", "None"])
    def test_parse_rejects(self, text: str) -> None:
        assert sslcommerz.parse_taka(text) is None


class TestSignature:
    provider = sslcommerz.SslcommerzProvider()

    def test_genuine_ipn(self, payment: Payment) -> None:
        assert self.provider.signature_valid(_ipn(payment), "")

    def test_tampered_field(self, payment: Payment) -> None:
        ipn = _ipn(payment)
        ipn["amount"] = "1.00"

        assert not self.provider.signature_valid(ipn, "")

    def test_signed_with_another_password(self, payment: Payment) -> None:
        ipn = _sign(_load("ipn_valid.json", txn_id=payment.provider_txn_id), password="other")

        assert not self.provider.signature_valid(ipn, "")

    def test_missing_signature(self, payment: Payment) -> None:
        ipn = _ipn(payment)
        del ipn["verify_sign"]

        assert not self.provider.signature_valid(ipn, "")

    def test_signature_must_cover_tran_id_and_status(self, payment: Payment) -> None:
        ipn = _load("ipn_valid.json", txn_id=payment.provider_txn_id)
        ipn["verify_key"] = "amount,val_id"

        assert not self.provider.signature_valid(_sign(ipn), "")

    def test_not_configured_rejects_everything(self, payment: Payment, settings: Any) -> None:
        ipn = _ipn(payment)
        settings.SSLCOMMERZ_STORE_PASSWORD = ""

        assert not self.provider.signature_valid(ipn, "")


class TestCreateSession:
    def _request(self, payment: Payment) -> SessionRequest:
        return SessionRequest(
            txn_id=payment.provider_txn_id,
            amount_paisa=payment.amount_paisa,
            order_number=payment.order.number,
            customer_name="Rahim",
            email="guest@example.com",
            phone="01711000000",
            address_line="House 1",
            area="Dhanmondi",
            district="Dhaka",
            return_url="https://shop.example/payments/return/x/",
            notify_url="https://shop.example/payments/webhook/sslcommerz/",
        )

    def test_posts_the_order_and_returns_the_gateway_page(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        gateway.replies[sslcommerz.SESSION_PATH] = _load("session_success.json")

        session = sslcommerz.SslcommerzProvider().create_session(self._request(payment))

        assert session.redirect_url == "https://sandbox.sslcommerz.com/EasyCheckOut/DUMMY-SESSION"
        [(method, url, params)] = gateway.calls
        assert (method, url) == ("POST", "https://sandbox.sslcommerz.com/gwprocess/v4/api.php")
        assert params["store_id"] == "test-store"
        assert params["total_amount"] == "1310.00"
        assert params["currency"] == "BDT"
        assert params["tran_id"] == payment.provider_txn_id
        assert params["ipn_url"] == "https://shop.example/payments/webhook/sslcommerz/"
        assert params["success_url"] == params["fail_url"] == params["cancel_url"]

    def test_live_url_when_not_sandbox(
        self, gateway: FakeGateway, payment: Payment, settings: Any
    ) -> None:
        settings.SSLCOMMERZ_SANDBOX = False
        gateway.replies[sslcommerz.SESSION_PATH] = _load("session_success.json")

        sslcommerz.SslcommerzProvider().create_session(self._request(payment))

        assert gateway.paths() == ["https://securepay.sslcommerz.com/gwprocess/v4/api.php"]

    def test_refused_session_raises(self, gateway: FakeGateway, payment: Payment) -> None:
        gateway.replies[sslcommerz.SESSION_PATH] = {
            "status": "FAILED",
            "failedreason": "Store Credential Error Or Store is De-active",
        }

        with pytest.raises(ProviderError):
            sslcommerz.SslcommerzProvider().create_session(self._request(payment))

    def test_not_configured_raises_without_calling(
        self, gateway: FakeGateway, payment: Payment, settings: Any
    ) -> None:
        settings.SSLCOMMERZ_STORE_ID = ""

        with pytest.raises(ProviderError, match="not configured"):
            sslcommerz.SslcommerzProvider().create_session(self._request(payment))
        assert gateway.calls == []


class TestCheckout:
    def test_online_checkout_redirects_to_the_gateway(
        self, client: Client, gateway: FakeGateway, settings: Any
    ) -> None:
        settings.ONLINE_PAYMENT_PROVIDER = "sslcommerz"
        gateway.replies[sslcommerz.SESSION_PATH] = _load("session_success.json")
        variant = f.VariantFactory.create(stock=5)
        client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 1})

        response = place(client)

        assert response["Location"] == "https://sandbox.sslcommerz.com/EasyCheckOut/DUMMY-SESSION"
        payment = Payment.objects.get()
        assert (payment.provider, payment.status) == ("sslcommerz", "pending")
        assert payment.order.status == "pending_payment"

    def test_provider_down_places_no_order_and_keeps_the_cart(
        self, client: Client, gateway: FakeGateway, settings: Any
    ) -> None:
        settings.ONLINE_PAYMENT_PROVIDER = "sslcommerz"
        gateway.replies[sslcommerz.SESSION_PATH] = ProviderError("timeout")
        variant = f.VariantFactory.create(stock=5)
        client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 2})

        response = place(client)

        assert response["Location"] == "/checkout/review/"
        assert not Order.objects.exists()
        assert not Payment.objects.exists()
        variant.refresh_from_db()
        assert variant.stock == 5
        page = client.get("/checkout/review/").content.decode()
        assert "couldn&#x27;t reach the payment provider" in page


class TestIpn:
    def _post(self, client: Client, ipn: dict[str, Any]) -> Any:
        return client.post(IPN_URL, ipn)  # form-encoded, as SSLCommerz sends it

    def test_valid_ipn_is_accepted_then_validated_and_paid(
        self,
        client: Client,
        gateway: FakeGateway,
        payment: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        _validation_ok(gateway, payment)

        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            response = self._post(client, _ipn(payment))

        # The request only checks the signature; validation is queued for Celery.
        assert (response.status_code, response.json()) == (200, {"status": "accepted"})
        assert gateway.calls == []
        assert _status(payment) == ("pending", "pending_payment")

        callbacks[0]()  # the worker runs the task

        assert _status(payment) == ("succeeded", "paid")
        [(_, url, params)] = gateway.calls
        assert url.endswith(sslcommerz.VALIDATION_PATH)
        assert params["val_id"] == "2611301701290KxRnZ4mWqZ8YpT"
        event = payment.events.get()
        assert (event.provider_event_id, event.signature_valid) == (
            "2611301701290KxRnZ4mWqZ8YpT",
            True,
        )

    def test_acceptance_same_ipn_twice_changes_nothing_the_second_time(
        self,
        client: Client,
        gateway: FakeGateway,
        payment: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
    ) -> None:
        _validation_ok(gateway, payment)
        ipn = _ipn(payment)
        with django_capture_on_commit_callbacks(execute=True):
            self._post(client, ipn)
        assert _status(payment) == ("succeeded", "paid")
        before = (
            PaymentEvent.objects.count(),
            payment.order.status_events.count(),
            payment.order.stock_reservations.get().status,
        )

        with django_capture_on_commit_callbacks(execute=True):
            response = self._post(client, ipn)

        assert response.status_code == 200
        assert _status(payment) == ("succeeded", "paid")
        after = (
            PaymentEvent.objects.count(),
            payment.order.status_events.count(),
            payment.order.stock_reservations.get().status,
        )
        assert after == before
        assert _handle(ipn) is services.WebhookOutcome.DUPLICATE

    def test_acceptance_bad_signature_is_rejected_and_logged(
        self,
        client: Client,
        gateway: FakeGateway,
        payment: Payment,
        django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        ipn = _ipn(payment)
        ipn["amount"] = "1.00"  # tampered after signing

        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            response = self._post(client, ipn)

        assert (response.status_code, response.json()) == (400, {"status": "rejected"})
        assert callbacks == []  # nothing queued
        assert gateway.calls == []  # SSLCommerz never asked
        assert _status(payment) == ("pending", "pending_payment")
        event = PaymentEvent.objects.get()
        assert (event.signature_valid, event.payment) == (False, None)
        assert event.payload["verify_sign"] == "[redacted]"
        assert "Rejected sslcommerz webhook: bad signature" in caplog.text

    def test_validation_refusal_is_rejected_and_logged(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        gateway.replies[sslcommerz.VALIDATION_PATH] = {"status": "INVALID_TRANSACTION"}

        outcome = _handle(_ipn(payment))

        assert outcome is services.WebhookOutcome.REJECTED
        assert _status(payment) == ("pending", "pending_payment")
        assert PaymentEvent.objects.get().signature_valid is False

    def test_validation_for_another_transaction_is_rejected(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        _validation_ok(gateway, payment, tran_id="someone-else")

        outcome = _handle(_ipn(payment))

        assert outcome is services.WebhookOutcome.REJECTED
        assert _status(payment) == ("pending", "pending_payment")

    def test_amount_mismatch_flags_the_order(self, gateway: FakeGateway, payment: Payment) -> None:
        _validation_ok(gateway, payment, amount="10.00")

        outcome = _handle(_ipn(payment))

        assert outcome is services.WebhookOutcome.NEEDS_REVIEW
        assert _status(payment) == ("needs_review", "pending_payment")  # PAY-6: not paid
        assert payment.order.needs_review

    def test_other_currency_flags_the_order(self, gateway: FakeGateway, payment: Payment) -> None:
        _validation_ok(gateway, payment, currency="USD")

        outcome = _handle(_ipn(payment))

        assert outcome is services.WebhookOutcome.NEEDS_REVIEW
        assert _status(payment) == ("needs_review", "pending_payment")

    def test_failed_ipn_marks_the_payment_failed_without_asking(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        ipn = _ipn(payment, status="FAILED", val_id="")

        outcome = services.handle_webhook(provider="sslcommerz", payload=ipn, signature="")

        assert outcome is services.WebhookOutcome.PROCESSED
        assert gateway.calls == []
        assert _status(payment) == ("failed", "pending_payment")

    def test_validation_api_down_raises_and_records_nothing(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        gateway.replies[sslcommerz.VALIDATION_PATH] = ProviderError("timeout")

        # The Celery task retries on ProviderError; nothing is written meanwhile.
        with pytest.raises(ProviderError):
            services.handle_webhook(provider="sslcommerz", payload=_ipn(payment), signature="")

        assert not PaymentEvent.objects.exists()
        assert _status(payment) == ("pending", "pending_payment")

    def test_audit_log_keeps_the_validation_reply_without_secrets(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        _validation_ok(gateway, payment)

        services.handle_webhook(provider="sslcommerz", payload=_ipn(payment), signature="")

        stored = payment.events.get().payload
        assert stored["verify_sign"] == stored["verify_key"] == "[redacted]"
        assert stored["verification"]["status"] == "VALID"
        assert "test-store-password" not in json.dumps(stored)


class TestQuery:
    provider = sslcommerz.SslcommerzProvider()

    def test_paid_transaction(self, gateway: FakeGateway, payment: Payment) -> None:
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#query"] = _load(
            "query_valid.json", txn_id=payment.provider_txn_id, amount=_amount(payment)
        )

        event = self.provider.query(payment.provider_txn_id)

        assert event is not None
        assert (event.event_id, event.succeeded, event.amount_paisa) == (
            "2611301701290KxRnZ4mWqZ8YpT",
            True,
            payment.amount_paisa,
        )
        assert gateway.calls[0][2]["tran_id"] == payment.provider_txn_id

    def test_failed_transaction(self, gateway: FakeGateway, payment: Payment) -> None:
        reply = _load("query_valid.json", txn_id=payment.provider_txn_id, amount="1.00")
        reply["element"][0]["status"] = "FAILED"
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#query"] = reply

        event = self.provider.query(payment.provider_txn_id)

        assert event is not None
        assert event.succeeded is False

    @pytest.mark.parametrize("element", [[], [{"status": "PENDING"}]])
    def test_nothing_settled_yet(
        self, gateway: FakeGateway, payment: Payment, element: list[Any]
    ) -> None:
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#query"] = {
            "APIConnect": "DONE",
            "no_of_trans_found": len(element),
            "element": element,
        }

        assert self.provider.query(payment.provider_txn_id) is None

    def test_api_refusal_raises(self, gateway: FakeGateway, payment: Payment) -> None:
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#query"] = {"APIConnect": "INVALID_REQUEST"}

        with pytest.raises(ProviderError):
            self.provider.query(payment.provider_txn_id)

    def test_reconciliation_pays_through_the_query(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#query"] = _load(
            "query_valid.json", txn_id=payment.provider_txn_id, amount=_amount(payment)
        )

        assert services.reconcile_payment(payment_id=payment.pk) is True

        assert _status(payment) == ("succeeded", "paid")
        # The IPN arriving afterwards carries the same val_id: a duplicate (PAY-4).
        _validation_ok(gateway, payment)
        outcome = _handle(_ipn(payment))
        assert outcome is services.WebhookOutcome.DUPLICATE


class TestRefund:
    provider = sslcommerz.SslcommerzProvider()

    def test_refunds_the_bank_transaction_in_full(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        txn = payment.provider_txn_id
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#query"] = _load(
            "query_valid.json", txn_id=txn, amount=_amount(payment)
        )
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#refund"] = _load(
            "refund_success.json", txn_id=txn
        )

        result = self.provider.refund(txn_id=txn, amount_paisa=payment.amount_paisa, reason="x")

        assert result.ref == "5f3a1c2b9e8d7"
        params = gateway.calls[-1][2]
        assert params["bank_tran_id"] == "261130170129PIcJk3b0Uo7QHS6"
        assert params["refund_amount"] == "1310.00"
        assert params["refe_id"] == txn

    def test_refused_refund_raises(self, gateway: FakeGateway, payment: Payment) -> None:
        txn = payment.provider_txn_id
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#query"] = _load(
            "query_valid.json", txn_id=txn, amount=_amount(payment)
        )
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#refund"] = {
            "APIConnect": "DONE",
            "status": "failed",
            "errorReason": "Already refunded",
        }

        with pytest.raises(ProviderError):
            self.provider.refund(txn_id=txn, amount_paisa=payment.amount_paisa, reason="x")

    def test_nothing_paid_raises_without_refunding(
        self, gateway: FakeGateway, payment: Payment
    ) -> None:
        gateway.replies[f"{sslcommerz.MERCHANT_PATH}#query"] = {
            "APIConnect": "DONE",
            "no_of_trans_found": 0,
            "element": [],
        }

        with pytest.raises(ProviderError):
            self.provider.refund(txn_id=payment.provider_txn_id, amount_paisa=1, reason="x")
        assert len(gateway.calls) == 1  # the query only


class TestHttp:
    def test_only_https(self) -> None:
        with pytest.raises(ValueError, match="HTTPS"):
            http.request_json("GET", "http://sandbox.sslcommerz.com/x", {})

    def test_network_error_becomes_provider_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def unreachable(*args: Any, **kwargs: Any) -> Any:
            raise TimeoutError

        monkeypatch.setattr(urllib.request, "urlopen", unreachable)

        with pytest.raises(ProviderError):
            http.request_json("GET", "https://sandbox.sslcommerz.com/x", {"store_passwd": "s"})
