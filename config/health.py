"""Health endpoints for container orchestrators (SPEC §4).

- /healthz — liveness: the process is up and serving. Checks no dependencies, so a database
  outage never makes Kubernetes restart healthy web pods.
- /readyz  — readiness: the database and Redis are reachable. A failing pod is taken out of
  load balancing until it recovers.

They live in config/ rather than a domain app because they belong to the platform, not to a
bounded context.
"""

import logging

import redis
from django.conf import settings
from django.db import connection
from django.http import HttpRequest, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)


@never_cache
@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok"})


def check_database() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()


def check_redis() -> None:
    timeout = settings.READINESS_TIMEOUT_SECONDS
    client = redis.Redis.from_url(
        settings.REDIS_URL, socket_connect_timeout=timeout, socket_timeout=timeout
    )
    try:
        client.ping()
    finally:
        client.close()


CHECKS = {"database": check_database, "redis": check_redis}


@never_cache
@require_GET
def readyz(request: HttpRequest) -> JsonResponse:
    results: dict[str, str] = {}
    for name, check in CHECKS.items():
        try:
            check()
        except Exception:
            # Log the detail for operators; don't leak it in the response body.
            logger.exception("readiness check failed: %s", name)
            results[name] = "error"
        else:
            results[name] = "ok"

    ready = all(value == "ok" for value in results.values())
    return JsonResponse(
        {"status": "ok" if ready else "error", "checks": results},
        status=200 if ready else 503,
    )
