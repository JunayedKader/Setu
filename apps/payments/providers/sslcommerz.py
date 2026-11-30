"""`sslcommerz` provider (PAY-2): SSLCommerz hosted checkout, sandbox by default.

How a payment goes:
1. create_session posts the order to SSLCommerz's session API and gets a GatewayPageURL.
2. The customer pays there. SSLCommerz sends the browser back to our return URL (which only
   shows the status, PAY-3) and POSTs an IPN to our notify URL.
3. The IPN's `verify_sign` is checked locally (PAY-5). The payment is then confirmed with the
   validation API using the IPN's `val_id`, in a Celery task. Only that reply marks it paid.
4. If an IPN never arrives, the reconciliation job (PAY-7) asks the transaction-query API.

Amounts are taka strings like "1250.00". They're turned into integer paisa by plain string
parsing, never through float or Decimal (CLAUDE.md money rule).

API reference: https://developer.sslcommerz.com/doc/v4/
"""

import hashlib
import hmac
import logging
import re
from collections.abc import Mapping
from typing import Any, ClassVar

from django.conf import settings

from apps.payments.providers import http
from apps.payments.providers.base import (
    CheckoutSession,
    ProviderError,
    RefundResult,
    SessionRequest,
    VerifiedEvent,
)

logger = logging.getLogger(__name__)

SANDBOX_URL = "https://sandbox.sslcommerz.com"
LIVE_URL = "https://securepay.sslcommerz.com"
SESSION_PATH = "/gwprocess/v4/api.php"
VALIDATION_PATH = "/validator/api/validationserverAPI.php"
# Transaction query and refunds share one endpoint; the parameters decide which it is.
MERCHANT_PATH = "/validator/api/merchantTransIDvalidationAPI.php"

# Validation / query statuses meaning "paid". VALIDATED = we (or someone) validated it before.
_PAID = frozenset({"VALID", "VALIDATED"})
# Final statuses meaning "not paid". PENDING and anything unknown mean "still open".
_NOT_PAID = frozenset({"FAILED", "CANCELLED", "EXPIRED", "UNATTEMPTED"})
MAX_ID_LENGTH = 100  # PaymentEvent.provider_event_id
_TAKA = re.compile(r"^(\d{1,12})(?:\.(\d{1,2}))?$")


def format_taka(paisa: int) -> str:
    """12_500 → "125.00"."""
    return f"{paisa // 100}.{paisa % 100:02d}"


def parse_taka(value: object) -> int | None:
    """ "125.00" / "125.5" / "125" → paisa. None for anything else (negative, 3 decimals, …)."""
    match = _TAKA.match(str(value).strip())
    if match is None:
        return None
    taka, fraction = match.groups()
    return int(taka) * 100 + int((fraction or "0").ljust(2, "0"))


def _md5(text: str) -> str:
    # MD5 is SSLCommerz's choice for verify_sign, not ours. It's only the first, local check:
    # the validation API reply is what proves a payment.
    return hashlib.md5(text.encode()).hexdigest()  # noqa: S324


class SslcommerzProvider:
    name: ClassVar[str] = "sslcommerz"
    verify_needs_network: ClassVar[bool] = True

    # ------------------------------------------------------------------ config
    @property
    def _store_id(self) -> str:
        return str(settings.SSLCOMMERZ_STORE_ID)

    @property
    def _store_password(self) -> str:
        return str(settings.SSLCOMMERZ_STORE_PASSWORD)

    def _url(self, path: str) -> str:
        return (SANDBOX_URL if settings.SSLCOMMERZ_SANDBOX else LIVE_URL) + path

    def _credentials(self) -> dict[str, str]:
        if not (self._store_id and self._store_password):
            raise ProviderError("SSLCommerz is not configured (SSLCOMMERZ_STORE_ID/PASSWORD)")
        return {"store_id": self._store_id, "store_passwd": self._store_password}

    # ------------------------------------------------------------------ PAY-1
    def create_session(self, request: SessionRequest) -> CheckoutSession:
        reply = http.request_json(
            "POST",
            self._url(SESSION_PATH),
            {
                **self._credentials(),
                "total_amount": format_taka(request.amount_paisa),
                "currency": "BDT",
                "tran_id": request.txn_id,
                # One return page for every outcome; it shows what the server knows (PAY-3).
                "success_url": request.return_url,
                "fail_url": request.return_url,
                "cancel_url": request.return_url,
                "ipn_url": request.notify_url,
                "cus_name": request.customer_name,
                "cus_email": request.email,
                "cus_phone": request.phone,
                "cus_add1": request.address_line,
                "cus_add2": request.area,
                "cus_city": request.district,
                "cus_country": "Bangladesh",
                # We deliver ourselves; SSLCommerz doesn't need the shipping details.
                "shipping_method": "NO",
                "product_name": f"Setu order {request.order_number}",
                "product_category": "general",
                "product_profile": "general",
            },
        )
        url = str(reply.get("GatewayPageURL") or "")
        if reply.get("status") != "SUCCESS" or not url.startswith("https://"):
            logger.error("SSLCommerz refused the session: %s", reply.get("failedreason", "?"))
            raise ProviderError("SSLCommerz refused the session")
        return CheckoutSession(redirect_url=url)

    def signature_valid(self, payload: Mapping[str, Any], signature: str) -> bool:
        """SSLCommerz's IPN signature (`signature` is unused: it's inside the payload).

        verify_sign = md5 of "k1=v1&k2=v2…" over the fields named in verify_key plus
        store_passwd=md5(password), sorted by key.
        """
        if not self._store_password:
            return False
        verify_sign = str(payload.get("verify_sign", ""))
        keys = [k for k in str(payload.get("verify_key", "")).split(",") if k]
        if not verify_sign or not keys or any(k not in payload for k in keys):
            return False
        fields = {k: str(payload[k]) for k in keys}
        fields["store_passwd"] = _md5(self._store_password)
        expected = _md5("&".join(f"{k}={fields[k]}" for k in sorted(fields)))
        # Signs only the fields it lists: they must include the ones we act on.
        signed_enough = {"tran_id", "status"} <= set(keys)
        return signed_enough and _constant_time_equal(expected, verify_sign)

    def verify(self, payload: Mapping[str, Any], signature: str) -> VerifiedEvent | None:
        if not self.signature_valid(payload, signature):
            return None
        txn_id = str(payload["tran_id"])
        status = str(payload["status"]).upper()
        if status in _NOT_PAID:
            # A genuine "not paid" IPN. Acting on it is harmless: a later success still wins.
            return _event(f"ipn:{txn_id}:{status}", txn_id, 0, succeeded=False, raw={})
        val_id = str(payload.get("val_id", ""))
        if status != "VALID" or not val_id:
            return None
        reply = http.request_json(
            "GET",
            self._url(VALIDATION_PATH),
            {"val_id": val_id, **self._credentials(), "v": "1", "format": "json"},
        )
        if reply.get("status") not in _PAID:
            logger.warning("SSLCommerz validation refused val_id: %s", reply.get("status"))
            return None
        if str(reply.get("tran_id")) != txn_id or str(reply.get("val_id", val_id)) != val_id:
            logger.warning("SSLCommerz validation reply is for another transaction")
            return None
        return _paid_event(reply)

    def query(self, txn_id: str) -> VerifiedEvent | None:
        reply = self._query(txn_id)
        elements = [e for e in reply.get("element") or [] if isinstance(e, dict)]
        for element in elements:
            if str(element.get("status")).upper() in _PAID and element.get("tran_id") == txn_id:
                return _paid_event(element)
        statuses = {str(e.get("status")).upper() for e in elements}
        if statuses and statuses <= _NOT_PAID:
            status = sorted(statuses)[0]
            return _event(f"query:{txn_id}:{status}", txn_id, 0, succeeded=False, raw=reply)
        return None  # never attempted, or still pending

    def refund(self, *, txn_id: str, amount_paisa: int, reason: str) -> RefundResult:
        # The refund API wants SSLCommerz's bank transaction ID, which the query gives us.
        paid = next(
            (
                e
                for e in self._query(txn_id).get("element") or []
                if isinstance(e, dict) and str(e.get("status")).upper() in _PAID
            ),
            None,
        )
        if paid is None or not paid.get("bank_tran_id"):
            raise ProviderError("SSLCommerz has no paid transaction to refund")
        reply = http.request_json(
            "GET",
            self._url(MERCHANT_PATH),
            {
                "bank_tran_id": str(paid["bank_tran_id"]),
                "refund_amount": format_taka(amount_paisa),
                "refund_remarks": reason[:255],
                "refe_id": txn_id,
                **self._credentials(),
                "v": "1",
                "format": "json",
            },
        )
        # "processing" = accepted, the bank completes it later. Both count as refund issued.
        if reply.get("APIConnect") != "DONE" or reply.get("status") not in {
            "success",
            "processing",
        }:
            logger.error("SSLCommerz refused the refund: %s", reply.get("errorReason", "?"))
            raise ProviderError("SSLCommerz refused the refund")
        return RefundResult(ref=str(reply.get("refund_ref_id") or ""), raw=reply)

    # ------------------------------------------------------------------ helpers
    def _query(self, txn_id: str) -> dict[str, Any]:
        reply = http.request_json(
            "GET",
            self._url(MERCHANT_PATH),
            {"tran_id": txn_id, **self._credentials(), "v": "1", "format": "json"},
        )
        if reply.get("APIConnect") != "DONE":
            raise ProviderError(f"SSLCommerz query failed: {reply.get('APIConnect')}")
        return reply


def _constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.lower(), b.lower())


def _event(
    event_id: str,
    txn_id: str,
    amount_paisa: int,
    *,
    succeeded: bool,
    raw: Mapping[str, Any],
    currency: str = "BDT",
) -> VerifiedEvent | None:
    if not all(0 < len(i) <= MAX_ID_LENGTH for i in (event_id, txn_id)):
        return None
    return VerifiedEvent(
        event_id=event_id,
        txn_id=txn_id,
        amount_paisa=amount_paisa,
        succeeded=succeeded,
        currency=currency,
        raw=raw,
    )


def _paid_event(reply: Mapping[str, Any]) -> VerifiedEvent | None:
    """A validation / query element with status VALID(ATED) → a succeeded event."""
    amount = parse_taka(reply.get("amount", ""))
    if amount is None:
        logger.error("SSLCommerz sent an unreadable amount for %s", reply.get("tran_id"))
        return None
    return _event(
        str(reply.get("val_id", "")),
        str(reply.get("tran_id", "")),
        amount,
        succeeded=True,
        raw=reply,
        currency=str(reply.get("currency", "")),
    )
