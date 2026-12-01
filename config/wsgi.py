import os

from django.core.wsgi import get_wsgi_application

from config.observability import tracing

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

# Before the WSGI handler exists: the Django instrumentation adds a middleware. Runs in each
# Gunicorn worker after the fork (see config/observability/tracing.py). No-op when tracing is off.
tracing.setup("setu-web")

application = get_wsgi_application()
