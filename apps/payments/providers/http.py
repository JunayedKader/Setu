"""The one place payment providers make HTTP calls.

Standard library only (no new dependency): providers here make a handful of small form-encoded or
query-string requests and read a JSON reply. Tests replace `request_json` with a recorded reply,
so no test ever reaches the network.
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any, Literal

logger = logging.getLogger(__name__)

# A provider that doesn't answer within this many seconds counts as down (ProviderError). Short,
# because create_session runs inside the customer's checkout request.
TIMEOUT_SECONDS = 10


class ProviderError(Exception):
    """The provider couldn't be reached or sent back something unusable. Safe to retry."""


def request_json(
    method: Literal["GET", "POST"], url: str, params: Mapping[str, str]
) -> dict[str, Any]:
    """GET with `params` in the query string, or POST them form-encoded; return the JSON object.

    Raises ProviderError on network errors, timeouts, HTTP errors and non-object replies. The
    URL and params are never logged: params carry the store password.
    """
    if not url.startswith("https://"):
        raise ValueError("Payment providers are called over HTTPS only")
    encoded = urllib.parse.urlencode(params)
    if method == "GET":
        req = urllib.request.Request(f"{url}?{encoded}", method="GET")  # noqa: S310 — https only
    else:
        req = urllib.request.Request(  # noqa: S310 — https only (checked above)
            url,
            data=encoded.encode(),
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            body = response.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # URLError covers HTTPError (4xx/5xx). Only the host is logged, never the query.
        logger.warning(
            "Payment provider call to %s failed: %s",
            urllib.parse.urlsplit(url).netloc,
            type(exc).__name__,
        )
        raise ProviderError(type(exc).__name__) from exc
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise ProviderError("reply is not JSON") from exc
    if not isinstance(data, dict):
        raise ProviderError("reply is not a JSON object")
    return data
