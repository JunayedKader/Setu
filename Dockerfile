# =============================================================================
# Setu — DEVELOPMENT image (Phase 0)
#
# One stage, dev dependencies included, source code bind-mounted by Compose.
# Phase 12 replaces this with a multi-stage production build: small runtime
# image, no dev deps, read-only filesystem, base image pinned by digest.
# =============================================================================

# -----------------------------------------------------------------------------
# uv binary source. Copying the static binary from Astral's image is faster and
# more reproducible than `pip install uv` or a curl | sh installer.
# Pinned to an exact version: a floating tag would change builds silently.
# -----------------------------------------------------------------------------
FROM ghcr.io/astral-sh/uv:0.13.10 AS uv

# -----------------------------------------------------------------------------
# Base: official Python, "slim" variant on Debian trixie.
#   - slim (~45 MB) instead of the full image (~400 MB): no compilers needed,
#     because psycopg ships as a binary wheel.
#   - Debian rather than Alpine: Alpine's musl libc breaks many Python wheels
#     and makes builds slower.
#   - Exact patch tag (3.12.16), never `3.12` or `latest`.
# -----------------------------------------------------------------------------
FROM python:3.12.16-slim-trixie

# PYTHONDONTWRITEBYTECODE: no .pyc files littering the bind-mounted source.
# PYTHONUNBUFFERED: logs reach `docker compose logs` immediately.
# UV_PROJECT_ENVIRONMENT: put the virtualenv in /opt/venv, OUTSIDE /app. Compose
#   mounts the source over /app, which would otherwise hide a /app/.venv.
# UV_PYTHON_DOWNLOADS=never: use this image's Python; never fetch another one.
# UV_LINK_MODE=copy: avoids hard-link warnings across filesystems.
# PATH: so `python`, `gunicorn`, `celery`, `pytest` resolve to the venv.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:${PATH}"

COPY --from=uv /uv /uvx /usr/local/bin/

# -----------------------------------------------------------------------------
# Non-root user. UID/GID 1000 matches the default WSL user, so files the
# container writes into the bind mount (caches, migrations) are owned by you,
# not by root. Override with --build-arg if your UID differs.
# -----------------------------------------------------------------------------
ARG UID=1000
ARG GID=1000
RUN groupadd --gid "${GID}" setu \
    && useradd --uid "${UID}" --gid setu --create-home --shell /bin/bash setu

WORKDIR /app

# -----------------------------------------------------------------------------
# Dependencies first, source code second. Docker caches each layer, so editing
# Python code doesn't re-install dependencies; only changing pyproject.toml or
# uv.lock does.
#   --frozen: install exactly what uv.lock says; fail if it's out of date.
#   Dev group is included by default (pytest, ruff, mypy) — this is a dev image.
#   The cache mount keeps uv's download cache between builds without baking it
#   into the image.
# -----------------------------------------------------------------------------
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen

# Source code. In Compose it's shadowed by the bind mount; it's copied anyway so
# the image also runs on its own (CI build job, `docker run`).
COPY --chown=setu:setu . .

USER setu

EXPOSE 8000

# Liveness check: /healthz needs no database. slim has no curl, so use Python.
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

# Default process: Gunicorn, the same server production uses. Compose adds
# --reload for development. Alternative not taken: `manage.py runserver` — it
# auto-reloads too, but then dev would run a different server than prod.
# Bind address, workers, graceful shutdown and logging: gunicorn.conf.py
# (Phase 11), read from the working directory. Exec form (a JSON list), so
# Gunicorn is PID 1 and receives SIGTERM itself; a shell in between would
# swallow it and Docker would SIGKILL after the grace period.
CMD ["gunicorn", "config.wsgi:application"]
