# =============================================================================
# Setu — one Dockerfile, two images (Phase 12)
#
#   uv ──┐
#   base ┼─► builder ──(venv + code + static)──► prod   ← CI builds, scans, pushes
#        └─► dev                                         ← Compose (`target: dev`)
#
# Multi-stage build: every FROM starts a fresh, empty stage. The final image
# holds ONLY the layers of the stage you build; anything from another stage
# crosses over only through an explicit `COPY --from=…`. So build tools (uv,
# its cache) and dev tools (pytest, ruff, mypy) never reach production.
#
# `docker build .` with no --target builds the LAST stage, which is `prod`:
# the safe default. Compose asks for `dev`.
# Alternative not taken: a separate Dockerfile.dev — two files would duplicate
# the base setup and slowly drift apart.
# =============================================================================

# -----------------------------------------------------------------------------
# Image pins: tag for humans, digest for machines.
#   A tag (3.12.16-slim-trixie) is a name the publisher can move to different
#   content. A digest (sha256:…) is the fingerprint of the content itself, so
#   it can never change. With both, Docker uses the digest and the tag is just
#   a readable label. Dependabot bumps both together (Step 6).
# -----------------------------------------------------------------------------
FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

# -----------------------------------------------------------------------------
# base: what EVERY stage shares — Python and the environment variables.
#   slim (Debian trixie): small, glibc (Python wheels just work). Alternatives
#   not taken: Alpine (musl breaks many wheels), distroless (ships Debian's
#   Python version, not ours), Chainguard (pinned versions are paid).
# -----------------------------------------------------------------------------
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base

# PYTHONDONTWRITEBYTECODE: Python never tries to write .pyc files at runtime
#   (prod's filesystem is read-only; the .pyc files are made at build time).
# PYTHONUNBUFFERED: log lines leave the container immediately.
# UV_PROJECT_ENVIRONMENT: the virtualenv lives in /opt/venv, outside /app.
# PATH: `python`, `gunicorn`, `celery` resolve to the venv.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:${PATH}"

WORKDIR /app

# -----------------------------------------------------------------------------
# builder: the workshop. Installs production packages and builds static files.
# Runs as root — fine, because none of this stage ships except what prod copies.
# -----------------------------------------------------------------------------
FROM base AS builder

COPY --from=uv /uv /usr/local/bin/

# UV_COMPILE_BYTECODE: compile every package to .pyc now, so the read-only
# container doesn't recompile them in memory on every start.
ENV UV_COMPILE_BYTECODE=1

# Same layer-cache trick as before: lock files first, code later.
#   --frozen:  install exactly what uv.lock says (fail if it's out of date)
#   --no-dev:  production packages only — no pytest, ruff, mypy
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

COPY . .

# Static files are built once, here, so every environment serves identical
# files (WhiteNoise). Settings need a few env vars just to import; these are
# throwaway values that exist only during this one RUN — no database or Redis
# is contacted. `base` settings use the same static storage as prod.
# Then compile our own code to .pyc as well (same reason as above).
RUN DJANGO_SECRET_KEY=build-only-not-a-secret \
    DATABASE_URL=sqlite:///unused.db \
    REDIS_URL=redis://unused:6379/0 \
    python manage.py collectstatic --noinput --settings=config.settings.base \
    && python -m compileall -q /app

# -----------------------------------------------------------------------------
# dev: what Compose runs (`make up`, `make test`). Dev packages included, user
# 1000 to match your WSL user, source bind-mounted over /app by Compose.
# Not hardened on purpose: it's never deployed.
# -----------------------------------------------------------------------------
FROM base AS dev

COPY --from=uv /uv /uvx /usr/local/bin/

ARG UID=1000
ARG GID=1000
RUN groupadd --gid "${GID}" setu \
    && useradd --uid "${UID}" --gid setu --create-home --shell /bin/bash setu

# All packages, dev group included (default for `uv sync`).
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen

COPY --chown=setu:setu . .

USER setu
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["gunicorn", "config.wsgi:application"]

# -----------------------------------------------------------------------------
# prod: the showroom — the image CI scans and pushes. LAST stage on purpose
# (default target). Contains: Python, /opt/venv, the code, static files.
# Does NOT contain: uv, dev packages, build caches, a shell user with a home.
# -----------------------------------------------------------------------------
FROM base AS prod

# A fixed, high UID (10001) with no login shell and no home directory.
#   Fixed: Kubernetes can enforce it (runAsUser, Phase 14/17).
#   High: never collides with a real user on the host.
#   Not 1000 like dev: prod has no bind mount to match.
RUN groupadd --gid 10001 setu \
    && useradd --uid 10001 --gid setu --no-create-home --shell /usr/sbin/nologin setu

# Take only the finished goods from the workshop. No --chown: the files stay
# owned by root, so the app user can READ its code but never change it —
# even before the filesystem is made read-only.
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app /app

# Production settings by default; every value they need comes from env.
ENV DJANGO_SETTINGS_MODULE=config.settings.prod

USER 10001:10001
EXPOSE 8000

# Liveness: /healthz needs no database. slim has no curl, so use Python.
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

# Exec form, so Gunicorn is PID 1 and gets SIGTERM itself (graceful shutdown).
# Settings (bind, workers, logging, Prometheus dir) come from gunicorn.conf.py.
# Worker and beat run this same image with a different command.
CMD ["gunicorn", "config.wsgi:application"]
