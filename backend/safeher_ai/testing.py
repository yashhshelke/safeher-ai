"""Shared test helpers.

``NoExternalCallsMixin`` makes it impossible for a test to reach a real
external service (Resend, SMTP, Google Maps, SMS gateways). Any attempt to open
a network connection fails the test immediately, e-mail goes to Django's
in-memory outbox, and credentials are cleared from the environment so no
provider is considered configured. Tests that exercise a provider code path
mock that provider explicitly.
"""
import os
from unittest import mock

from django.core import mail
from django.test import override_settings


class ExternalCallAttempted(AssertionError):
    """Raised when a test tries to use the network."""


def _blocked(*args, **kwargs):
    raise ExternalCallAttempted("Tests must not make network connections; mock the service instead.")


class NoExternalCallsMixin:
    """Mix in before a Django test case class (``class T(NoExternalCallsMixin, TestCase)``)."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("RESEND_API_KEY", "RESEND_FROM_EMAIL", "GOOGLE_MAPS_API_KEY"):
            os.environ.pop(name, None)

        settings_override = override_settings(
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
            EMAIL_HOST_USER="",
            EMAIL_HOST_PASSWORD="",
            GOOGLE_MAPS_API_KEY="",
        )
        settings_override.enable()
        self.addCleanup(settings_override.disable)

        for target in ("socket.socket.connect", "requests.sessions.Session.request"):
            patcher = mock.patch(target, side_effect=_blocked)
            patcher.start()
            self.addCleanup(patcher.stop)

        mail.outbox = []
