"""Request ID + access log. The outermost middleware, so it sees (and times) every response.

- Reuses a well-formed incoming X-Request-ID (nginx sets its own $request_id, so nginx's and
  Django's log lines share one ID), otherwise makes one.
- Returns it in the X-Request-ID response header, so a customer or a k6 run can quote it.
- Writes one `setu.request` log line per request: method, path, status, duration, user ID.
  This replaces Gunicorn's access log, which can't carry the request ID.

Probe and scrape paths (/healthz, /readyz, /metrics) are not logged: Kubernetes calls them every
few seconds and they'd drown the real traffic. They still get a request ID. Their database and Redis
calls aren't traced either: each would show up in Tempo as a trace of its own.
"""

import logging
import time
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse
from opentelemetry.instrumentation.utils import suppress_instrumentation

from config.observability import context

logger = logging.getLogger("setu.request")

QUIET_PATHS = frozenset({"/healthz", "/readyz", "/metrics"})


class RequestIdMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        rid = context.accept_or_new(request.headers.get("X-Request-ID"))
        token = context.request_id.set(rid)
        started = time.perf_counter()
        try:
            # Django turns exceptions from views and inner middleware into a 500 response before
            # it gets here, so the line below is written for errors too.
            if request.path in QUIET_PATHS:
                with suppress_instrumentation():
                    response = self.get_response(request)
            else:
                response = self.get_response(request)
            response["X-Request-ID"] = rid
            if request.path not in QUIET_PATHS:
                logger.info(
                    "request",
                    extra={
                        "method": request.method,
                        "path": request.path,
                        "status": response.status_code,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        "user_id": _user_id(request),
                    },
                )
            return response
        finally:
            context.request_id.reset(token)


def _user_id(request: HttpRequest) -> int | None:
    # No `user` attribute when a middleware answered before AuthenticationMiddleware (WhiteNoise).
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    pk: int = user.pk
    return pk
