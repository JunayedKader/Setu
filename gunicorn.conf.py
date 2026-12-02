# =============================================================================
# Gunicorn settings (Phase 11). Gunicorn reads ./gunicorn.conf.py from its
# working directory (/app) by itself, so every `gunicorn config.wsgi:application`
# (Dockerfile CMD, Compose, Kubernetes later) gets these settings. Command-line
# flags still win (Compose adds --reload in dev).
#
# What it sets up:
#   - worker count and timeouts from env (12-factor: same image, sized per environment)
#   - graceful shutdown on SIGTERM
#   - JSON logs for Gunicorn's own lines; no Gunicorn access log (our middleware writes one
#     with the request ID instead)
#   - Prometheus multi-process mode, so /metrics adds up every worker's numbers
# =============================================================================
import os
import shutil

bind = "0.0.0.0:8000"

# Sync workers: one request at a time each. 2 suits a laptop; on Kubernetes keep it low and scale
# with more pods (HPA, Phase 16). Alternative not taken: gthread/async workers — the app does
# its slow work (email, provider calls, thumbnails) in Celery, so requests are short.
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))

# A request running longer than this is killed and its worker replaced (Gunicorn's default 30 s).
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "30"))

# ---------------------------------------------------------------- graceful shutdown
# On SIGTERM (docker stop, a Kubernetes rollout) the master stops accepting connections and
# gives each worker this long to finish the request it's on; then it kills what's left.
# Compose's stop_grace_period for web (35 s) is longer, so Docker doesn't SIGKILL first.
graceful_timeout = int(os.environ.get("GUNICORN_GRACEFUL_TIMEOUT", "30"))
# Keep-alive connections from nginx/the gateway; a little longer than nginx's own idle timeout
# would be ideal, the default 2 s is fine behind a proxy that reconnects.
keepalive = 5

# No control socket. Gunicorn 25.1+ opens one for its `gunicornc` admin tool, in
# $XDG_RUNTIME_DIR or ~/.gunicorn/. The prod user has no home directory and the root filesystem
# is read-only, so creating it would fail; nothing in Setu uses gunicornc.
control_socket_disable = True

# ---------------------------------------------------------------- logging
# No access log here: config/observability/middleware.py logs every request with its request
# ID, status and duration; Gunicorn's line can't carry the ID. Errors and lifecycle lines
# ("Booting worker", "Handling signal: term") go to stderr as JSON through our formatter.
accesslog = None
errorlog = "-"
logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "config.observability.logging.JsonFormatter"}},
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json",
            "stream": "ext://sys.stderr",
        }
    },
    "loggers": {
        "gunicorn.error": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
if os.environ.get("LOG_FORMAT", "json") == "text":
    logconfig_dict = {}  # Gunicorn's own plain format

# ---------------------------------------------------------------- Prometheus multi-process
# Each worker is a separate process with its own counters. prometheus_client's multi-process
# mode has every worker write its values to files in this directory; /metrics reads them all.
# Set here (before any worker imports prometheus_client) rather than in Compose, so `make test`
# and `manage.py` commands, which don't run Gunicorn, stay in plain single-process mode.
# On Kubernetes this must be a writable emptyDir (the root filesystem goes read-only, Phase 12).
# prometheus_client checks the variable when it is first imported, and workers inherit the
# master's imports, so nothing here may import it before this line (child_exit imports late).
PROMETHEUS_DIR = os.environ.setdefault(
    "PROMETHEUS_MULTIPROC_DIR",
    "/tmp/setu-prometheus",  # noqa: S108 — private to this container
)


def on_starting(server):  # Gunicorn's hook signature: (server)
    # Stale files from a previous run would add old counts to the new ones.
    shutil.rmtree(PROMETHEUS_DIR, ignore_errors=True)
    os.makedirs(PROMETHEUS_DIR, exist_ok=True)


def child_exit(server, worker):
    # A dead worker's gauges must stop counting (its counters stay in the totals, as they should).
    from prometheus_client import multiprocess

    multiprocess.mark_process_dead(worker.pid)
