"""Health endpoints (SPEC §4): /healthz liveness, /readyz readiness."""

import pytest
from django.db import OperationalError
from django.test import Client
from pytest_django import Settings

from config import health


class TestHealthz:
    # No django_db marker: pytest-django raises if the view touches the database,
    # which is exactly the guarantee liveness needs.
    def test_returns_ok_without_touching_dependencies(self, client: Client) -> None:
        response = client.get("/healthz")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_is_never_cached(self, client: Client) -> None:
        response = client.get("/healthz")

        assert "no-cache" in response["Cache-Control"]

    def test_rejects_post(self, client: Client) -> None:
        assert client.post("/healthz").status_code == 405


@pytest.mark.django_db
class TestReadyz:
    def test_ready_when_database_and_redis_are_reachable(self, client: Client) -> None:
        # Real Postgres and Redis: Compose services locally, service containers in CI.
        response = client.get("/readyz")

        assert response.status_code == 200
        assert response.json() == {
            "status": "ok",
            "checks": {"database": "ok", "redis": "ok"},
        }

    def test_not_ready_when_redis_is_unreachable(self, client: Client, settings: Settings) -> None:
        # Port 1 on localhost has nothing listening: a real connection failure, no mock.
        settings.REDIS_URL = "redis://localhost:1/0"
        settings.READINESS_TIMEOUT_SECONDS = 0.2

        response = client.get("/readyz")

        assert response.status_code == 503
        assert response.json() == {
            "status": "error",
            "checks": {"database": "ok", "redis": "error"},
        }

    def test_not_ready_when_database_fails(
        self, client: Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Stopping the test database mid-run isn't practical, so simulate the driver error.
        def broken_database() -> None:
            raise OperationalError("connection refused")

        monkeypatch.setitem(health.CHECKS, "database", broken_database)

        response = client.get("/readyz")

        assert response.status_code == 503
        assert response.json()["checks"] == {"database": "error", "redis": "ok"}

    def test_error_detail_is_not_leaked(
        self, client: Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken_database() -> None:
            raise OperationalError("password authentication failed for user setu")

        monkeypatch.setitem(health.CHECKS, "database", broken_database)

        response = client.get("/readyz")

        assert b"password" not in response.content
