"""Shared pytest fixtures. pytest-django already provides client, settings, db, etc."""

from collections.abc import Iterator

import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """Each test starts with an empty cache, so rate-limit counters never leak between tests.

    Test settings use a local-memory cache, so this never touches the dev stack's Redis.
    """
    cache.clear()
    yield
    cache.clear()
