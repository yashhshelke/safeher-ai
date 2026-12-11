"""WSGI config for SafeHer AI."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "safeher_ai.settings")

application = get_wsgi_application()

# Train the risk model when the server starts instead of inside the first
# /api/risk/analyze/ request, which otherwise blocks that request for ~20 s and can
# exceed the worker timeout. With `gunicorn --preload` (start.sh) this happens once
# in the master process and the trained model is shared by every worker.
if os.getenv("SAFEHER_WARM_RISK_ENGINE", "1") == "1":
    from tracking.ml_engine import RiskMLEngine

    RiskMLEngine.get()
