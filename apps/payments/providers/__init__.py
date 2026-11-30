"""Payment providers behind one interface (PAY-1). Look one up with get_provider()."""

from apps.payments.providers.base import PaymentProvider
from apps.payments.providers.fake import FakeProvider


class UnknownProvider(Exception):
    pass


def get_provider(name: str) -> PaymentProvider:
    # sslcommerz, stripe and cod join in Phase 6.
    if name == FakeProvider.name:
        return FakeProvider()
    raise UnknownProvider(name)
