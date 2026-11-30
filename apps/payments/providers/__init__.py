"""Payment providers behind one interface (PAY-1). Look one up with get_provider()."""

from apps.payments.providers.base import PaymentProvider
from apps.payments.providers.cod import CodProvider
from apps.payments.providers.fake import FakeProvider
from apps.payments.providers.sslcommerz import SslcommerzProvider

# Stripe (PAY-2, optional) is dropped for v1: see the PLAN.md decision log.
_PROVIDERS: dict[str, type[PaymentProvider]] = {
    p.name: p for p in (FakeProvider, SslcommerzProvider, CodProvider)
}
# Providers the customer pays on a hosted page (checkout's "online payment").
ONLINE = frozenset({FakeProvider.name, SslcommerzProvider.name})


class UnknownProvider(Exception):
    pass


def get_provider(name: str) -> PaymentProvider:
    try:
        return _PROVIDERS[name]()
    except KeyError as exc:
        raise UnknownProvider(name) from exc
