"""Rate limiting for authentication and expensive endpoints.

Rates come from ``settings.SAFEHER_THROTTLE_RATES`` at request time (so they can
be tuned per environment and overridden in tests). Counters live in Django's
default cache, which is a shared database cache in production, so limits hold
across gunicorn workers.

SOS is deliberately not rate limited per request in the normal range. Repeated
SOS requests are de-duplicated in ``alerts.services.dispatch_sos`` so a real
emergency is never discarded, and only a very high hourly ceiling returns 429.
"""
import hashlib

from django.conf import settings
from rest_framework.exceptions import Throttled
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import exception_handler as drf_exception_handler

EMERGENCY_GUIDANCE = "If you are in danger, call 112 (or 100) now."


class _ScopedThrottle(SimpleRateThrottle):
    scope = ""

    def get_rate(self):
        if not getattr(settings, "SAFEHER_THROTTLING_ENABLED", True):
            return None
        return settings.SAFEHER_THROTTLE_RATES[self.scope]

    def allow_request(self, request, view):
        if self.rate is None:
            return True
        return super().allow_request(request, view)


class IPThrottle(_ScopedThrottle):
    """Limit by client address. ``NUM_PROXIES`` decides which X-Forwarded-For hop is trusted."""

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class UserThrottle(_ScopedThrottle):
    """Limit by authenticated user, falling back to the client address."""

    def get_cache_key(self, request, view):
        user = getattr(request, "user", None)
        ident = f"user-{user.pk}" if user is not None and user.is_authenticated else self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


class LoginIPThrottle(IPThrottle):
    scope = "login_ip"


class LoginUsernameThrottle(_ScopedThrottle):
    """Slows password guessing against one account from many addresses."""

    scope = "login_user"

    def get_cache_key(self, request, view):
        username = str(getattr(request, "data", {}).get("username", "")).strip().lower()
        if not username:
            return None
        digest = hashlib.sha256(username.encode("utf-8")).hexdigest()[:32]
        return self.cache_format % {"scope": self.scope, "ident": digest}


class RegisterIPThrottle(IPThrottle):
    scope = "register_ip"


class RefreshIPThrottle(IPThrottle):
    scope = "refresh_ip"


class ExpensiveUserThrottle(UserThrottle):
    scope = "expensive"


class MapsUserThrottle(UserThrottle):
    scope = "maps"


class SosUserThrottle(UserThrottle):
    scope = "sos"


def exception_handler(exc, context):
    """Default DRF handling, plus emergency guidance when an SOS request is throttled."""
    response = drf_exception_handler(exc, context)
    if response is not None and isinstance(exc, Throttled):
        request = context.get("request")
        path = getattr(request, "path", "")
        if path.startswith("/api/sos/") or path.startswith("/api/voice/"):
            response.data["emergency_guidance"] = EMERGENCY_GUIDANCE
        response.data["retry_after_seconds"] = int(exc.wait) if exc.wait is not None else None
    return response
