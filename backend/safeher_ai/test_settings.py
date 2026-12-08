"""Tests for environment-driven security settings.

Each case imports the settings module in a fresh interpreter, because the
values are computed once at import time from the process environment.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

BACKEND_DIR = Path(__file__).resolve().parent.parent
GOOD_KEY = "q7Zr-Lm2xV9aTbN4cYdE8fGhJkPsWu3oRiXvB6nHtM1yAzCe5"
PROD = {"DJANGO_DEBUG": "0", "DJANGO_ALLOWED_HOSTS": "api.example.com", "CORS_ALLOWED_ORIGINS": "https://app.example.com"}

PROBE = (
    "import json, django.conf as c;"
    "import safeher_ai.settings as s;"
    "print(json.dumps({'hosts': s.ALLOWED_HOSTS, 'cors': s.CORS_ALLOWED_ORIGINS,"
    " 'allow_all': getattr(s, 'CORS_ALLOW_ALL_ORIGINS', False), 'key': s.SECRET_KEY,"
    " 'redirect': getattr(s, 'SECURE_SSL_REDIRECT', False), 'session_secure': getattr(s, 'SESSION_COOKIE_SECURE', False),"
    " 'csrf_secure': getattr(s, 'CSRF_COOKIE_SECURE', False), 'hsts': getattr(s, 'SECURE_HSTS_SECONDS', 0),"
    " 'proxy': getattr(s, 'SECURE_PROXY_SSL_HEADER', None), 'silenced': getattr(s, 'SILENCED_SYSTEM_CHECKS', [])}))"
)


def load_settings(**env):
    """Import settings with only the given variables set. Returns (returncode, data, stderr)."""
    clean = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DJANGO_", "CORS_", "RENDER_"))
    }
    clean.update(env)
    clean["DJANGO_SETTINGS_MODULE"] = "safeher_ai.settings"
    proc = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=BACKEND_DIR,
        env=clean,
        capture_output=True,
        text=True,
    )
    data = json.loads(proc.stdout) if proc.returncode == 0 else None
    return proc.returncode, data, proc.stderr


class SecretKeyTests(SimpleTestCase):
    def test_debug_allows_development_fallback(self):
        code, data, _ = load_settings(DJANGO_DEBUG="1")
        self.assertEqual(code, 0)
        self.assertTrue(data["key"])

    def test_production_requires_secret_key(self):
        code, _, err = load_settings(DJANGO_DEBUG="0")
        self.assertNotEqual(code, 0)
        self.assertIn("DJANGO_SECRET_KEY", err)

    def test_production_rejects_development_placeholder(self):
        code, _, _ = load_settings(
            DJANGO_DEBUG="0", DJANGO_SECRET_KEY="unsafe-development-secret-key"
        )
        self.assertNotEqual(code, 0)

    def test_production_rejects_repetitive_key(self):
        code, _, _ = load_settings(**{**PROD, "DJANGO_SECRET_KEY": "x" * 60})
        self.assertNotEqual(code, 0)

    def test_production_rejects_django_insecure_prefix(self):
        code, _, _ = load_settings(
            **{**PROD, "DJANGO_SECRET_KEY": "django-insecure-" + GOOD_KEY}
        )
        self.assertNotEqual(code, 0)

    def test_production_rejects_short_key(self):
        code, _, _ = load_settings(DJANGO_DEBUG="0", DJANGO_SECRET_KEY="short")
        self.assertNotEqual(code, 0)

    def test_production_accepts_strong_key(self):
        code, data, _ = load_settings(**{**PROD, "DJANGO_SECRET_KEY": GOOD_KEY})
        self.assertEqual(code, 0)
        self.assertEqual(data["key"], GOOD_KEY)


class HostsAndCorsTests(SimpleTestCase):
    def test_debug_defaults_allow_local_development_only(self):
        _, data, _ = load_settings(DJANGO_DEBUG="1")
        self.assertIn("localhost", data["hosts"])
        self.assertNotIn("*", data["hosts"])
        self.assertIn("http://localhost:8080", data["cors"])
        self.assertFalse(data["allow_all"])

    def test_production_requires_hosts_and_origins(self):
        for missing in ("DJANGO_ALLOWED_HOSTS", "CORS_ALLOWED_ORIGINS"):
            env = {**PROD, "DJANGO_SECRET_KEY": GOOD_KEY}
            del env[missing]
            code, _, err = load_settings(**env)
            self.assertNotEqual(code, 0, missing)
            self.assertIn(missing, err)

    def test_production_has_no_wildcard_or_local_defaults(self):
        _, data, _ = load_settings(**{**PROD, "DJANGO_SECRET_KEY": GOOD_KEY})
        self.assertEqual(data["hosts"], ["api.example.com"])
        self.assertEqual(data["cors"], ["https://app.example.com"])
        self.assertFalse(data["allow_all"])

    def test_debug_is_refused_on_render(self):
        code, _, err = load_settings(DJANGO_DEBUG="1", RENDER="true")
        self.assertNotEqual(code, 0)
        self.assertIn("DJANGO_DEBUG", err)
    def test_production_reads_hosts_and_origins_from_environment(self):
        _, data, _ = load_settings(
            DJANGO_DEBUG="0",
            DJANGO_SECRET_KEY=GOOD_KEY,
            DJANGO_ALLOWED_HOSTS="api.example.com, other.example.com",
            CORS_ALLOWED_ORIGINS="https://app.example.com",
            RENDER_EXTERNAL_HOSTNAME="svc.onrender.com",
        )
        self.assertEqual(
            data["hosts"], ["api.example.com", "other.example.com", "svc.onrender.com"]
        )
        self.assertEqual(data["cors"], ["https://app.example.com"])

class HttpsSettingsTests(SimpleTestCase):
    def prod(self, **extra):
        return load_settings(**{**PROD, "DJANGO_SECRET_KEY": GOOD_KEY, **extra})[1]

    def test_production_enforces_https_and_secure_cookies(self):
        data = self.prod()
        self.assertTrue(data["redirect"])
        self.assertTrue(data["session_secure"])
        self.assertTrue(data["csrf_secure"])
        self.assertEqual(data["hsts"], 3600)

    def test_development_is_not_forced_onto_https(self):
        _, data, _ = load_settings(DJANGO_DEBUG="1")
        self.assertFalse(data["redirect"])
        self.assertFalse(data["session_secure"])
        self.assertFalse(data["csrf_secure"])
        self.assertEqual(data["hsts"], 0)

    def test_proxy_header_is_only_trusted_on_a_known_proxy(self):
        self.assertIsNone(self.prod()["proxy"])
        self.assertEqual(self.prod(RENDER="true")["proxy"], ["HTTP_X_FORWARDED_PROTO", "https"])
        self.assertEqual(self.prod(DJANGO_BEHIND_PROXY="1")["proxy"], ["HTTP_X_FORWARDED_PROTO", "https"])

    def test_https_options_can_be_overridden(self):
        data = self.prod(DJANGO_SECURE_SSL_REDIRECT="0", DJANGO_SECURE_HSTS_SECONDS="31536000")
        self.assertFalse(data["redirect"])
        self.assertEqual(data["hsts"], 31536000)

    def test_only_the_two_documented_hsts_checks_are_silenced(self):
        self.assertEqual(sorted(self.prod()["silenced"]), ["security.W005", "security.W021"])
        opted_in = self.prod(DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS="1", DJANGO_SECURE_HSTS_PRELOAD="1")
        self.assertEqual(opted_in["silenced"], [])