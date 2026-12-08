"""Rate limiting and SOS de-duplication tests.

Throttling is off during ``manage.py test`` so unrelated tests are not affected;
these tests switch it on with small limits. Nothing leaves the process: the
network is blocked, e-mail goes to the in-memory outbox and Google Maps is mocked.
"""
import logging
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import EmergencyContact, User
from alerts.models import EmergencyAlert
from safeher_ai.testing import NoExternalCallsMixin

PASSWORD = "S3cure-pass-phrase"
LOCATION = {"latitude": 19.0176, "longitude": 72.8562}


def rates(**overrides):
    base = {
        "login_ip": "1000/min", "login_user": "1000/min", "register_ip": "1000/min",
        "refresh_ip": "1000/min", "expensive": "1000/min", "maps": "1000/min", "sos": "1000/hour",
    }
    base.update(overrides)
    return base


def rest_framework(num_proxies):
    return {**settings.REST_FRAMEWORK, "NUM_PROXIES": num_proxies}


class ThrottleTestCase(NoExternalCallsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        cache.clear()
        self.addCleanup(cache.clear)
        override = override_settings(SAFEHER_THROTTLING_ENABLED=True, SAFEHER_THROTTLE_RATES=rates())
        override.enable()
        self.addCleanup(override.disable)
        self.alice = User.objects.create_user("alice", email="alice@example.test", password=PASSWORD)
        self.bob = User.objects.create_user("bob", email="bob@example.test", password=PASSWORD)

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
        return client

    def login(self, username="alice", password=PASSWORD, client=None, **extra):
        return (client or APIClient()).post(
            reverse("auth-login"), {"username": username, "password": password}, format="json", **extra
        )


class LoginThrottleTests(ThrottleTestCase):
    def test_repeated_logins_from_one_address_return_429_with_retry_information(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(login_ip="3/min")):
            statuses = [self.login(password="wrong-password").status_code for _ in range(3)]
            blocked = self.login(password="wrong-password")
        self.assertEqual(statuses, [400, 400, 400])
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertGreater(int(blocked["Retry-After"]), 0)
        self.assertIn("retry_after_seconds", blocked.data)
        self.assertNotIn("tokens", blocked.data)

    def test_a_throttled_login_never_succeeds_even_with_the_right_password(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(login_ip="2/min")):
            self.login(password="wrong-password")
            self.login(password="wrong-password")
            blocked = self.login()
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_normal_use_is_not_throttled(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(login_ip="20/min", login_user="8/min")):
            self.assertEqual(self.login().status_code, status.HTTP_200_OK)
            self.assertEqual(self.login(username="bob").status_code, status.HTTP_200_OK)

    def test_one_account_is_protected_when_guesses_come_from_many_addresses(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(login_user="3/min")):
            codes = [
                self.login(password="guess", REMOTE_ADDR=f"203.0.113.{i}").status_code for i in range(1, 4)
            ]
            blocked = self.login(password="guess", REMOTE_ADDR="203.0.113.99")
            other_account = self.login(username="bob", REMOTE_ADDR="203.0.113.99")
        self.assertEqual(codes, [400, 400, 400])
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(other_account.status_code, status.HTTP_200_OK)

    def test_username_limit_ignores_case_and_whitespace(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(login_user="2/min")):
            self.login(username="alice", password="x", REMOTE_ADDR="198.51.100.1")
            self.login(username="  ALICE ", password="x", REMOTE_ADDR="198.51.100.2")
            blocked = self.login(username="Alice", password="x", REMOTE_ADDR="198.51.100.3")
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_usernames_are_not_stored_in_cache_keys(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(login_user="5/min")):
            self.login(username="alice", password="x")
        keys = " ".join(str(k) for k in getattr(cache, "_cache", {}).keys())
        self.assertIn("login_user", keys)
        self.assertNotIn("alice", keys)

    def test_limits_can_be_disabled(self):
        with self.settings(SAFEHER_THROTTLING_ENABLED=False, SAFEHER_THROTTLE_RATES=rates(login_ip="1/min")):
            codes = {self.login(password="x").status_code for _ in range(5)}
        self.assertEqual(codes, {400})


class ProxyHandlingTests(ThrottleTestCase):
    def test_forged_forwarded_for_header_cannot_dodge_the_limit_without_a_proxy(self):
        with self.settings(REST_FRAMEWORK=rest_framework(0), SAFEHER_THROTTLE_RATES=rates(login_ip="2/min")):
            for i in range(2):
                self.login(password="x", HTTP_X_FORWARDED_FOR=f"10.0.0.{i}")
            blocked = self.login(password="x", HTTP_X_FORWARDED_FOR="10.0.0.200")
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_behind_one_proxy_only_the_proxy_appended_address_counts(self):
        with self.settings(REST_FRAMEWORK=rest_framework(1), SAFEHER_THROTTLE_RATES=rates(login_ip="2/min")):
            for _ in range(2):
                self.login(password="x", HTTP_X_FORWARDED_FOR="1.1.1.1, 192.0.2.10")
            # A different forged first hop with the same real client address is the same client.
            same_client = self.login(password="x", HTTP_X_FORWARDED_FOR="9.9.9.9, 192.0.2.10")
            # A different real client behind the proxy has its own allowance.
            other_client = self.login(password="x", HTTP_X_FORWARDED_FOR="1.1.1.1, 192.0.2.11")
        self.assertEqual(same_client.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(other_client.status_code, status.HTTP_400_BAD_REQUEST)

    def test_default_proxy_count_is_zero_in_development(self):
        self.assertEqual(settings.REST_FRAMEWORK["NUM_PROXIES"], 0)


class RegistrationAndRefreshThrottleTests(ThrottleTestCase):
    def register(self, name):
        return APIClient().post(
            reverse("auth-register"),
            {"username": name, "password": PASSWORD, "password_confirm": PASSWORD},
            format="json",
        )

    def test_registration_is_limited_per_address(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(register_ip="2/hour")):
            self.assertEqual(self.register("u1").status_code, status.HTTP_201_CREATED)
            self.assertEqual(self.register("u2").status_code, status.HTTP_201_CREATED)
            blocked = self.register("u3")
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertFalse(User.objects.filter(username="u3").exists())

    def test_token_refresh_is_limited_but_valid_refresh_works_within_the_limit(self):
        login = self.login()
        refresh = login.data["tokens"]["refresh"]
        with self.settings(SAFEHER_THROTTLE_RATES=rates(refresh_ip="2/min")):
            first = APIClient().post(reverse("token-refresh"), {"refresh": refresh}, format="json")
            second = APIClient().post(reverse("token-refresh"), {"refresh": first.data.get("refresh", refresh)}, format="json")
            blocked = APIClient().post(reverse("token-refresh"), {"refresh": "garbage"}, format="json")
        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", blocked)


class ExpensiveEndpointThrottleTests(ThrottleTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("tracking.views.gmap")
        gmap = patcher.start()
        self.addCleanup(patcher.stop)
        gmap.reverse_geocode.return_value = "Mock Street"
        gmap.classify_area_type.return_value = "normal"
        gmap.nearby_safe_places.return_value = []
        gmap._is_configured.return_value = False

    def analyze(self, client):
        return client.post(reverse("risk-analyze"), {"location": LOCATION, "hourOfDay": 13}, format="json")

    def test_risk_analysis_is_limited_per_user_not_globally(self):
        alice, bob = self.client_for(self.alice), self.client_for(self.bob)
        with self.settings(SAFEHER_THROTTLE_RATES=rates(expensive="3/min")):
            codes = [self.analyze(alice).status_code for _ in range(3)]
            blocked = self.analyze(alice)
            bob_ok = self.analyze(bob)
        self.assertEqual(codes, [200, 200, 200])
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", blocked)
        self.assertEqual(bob_ok.status_code, status.HTTP_200_OK)

    def test_maps_lookups_share_one_per_user_limit(self):
        alice = self.client_for(self.alice)
        with self.settings(SAFEHER_THROTTLE_RATES=rates(maps="2/min")):
            codes = [alice.get(reverse("routes-geocode")).status_code for _ in range(2)]
            blocked = alice.get(reverse("routes-geocode"))
            safe_zones = alice.get(reverse("safe-zones"))
        self.assertNotIn(429, codes)
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        # All Google Maps backed lookups share one per-user budget.
        self.assertEqual(safe_zones.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_agent_trigger_is_limited(self):
        alice = self.client_for(self.alice)
        with self.settings(SAFEHER_THROTTLE_RATES=rates(expensive="1/min")):
            ok = alice.post(reverse("agent-trigger"), {"riskScore": 10}, format="json")
            blocked = alice.post(reverse("agent-trigger"), {"riskScore": 10}, format="json")
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)


class SosSafetyTests(ThrottleTestCase):
    def setUp(self):
        super().setUp()
        EmergencyContact.objects.create(user=self.alice, name="Mira", phone="+910000000001", email="mira@example.test")
        self.alice_client = self.client_for(self.alice)

    def sos(self, client=None, **extra):
        return (client or self.alice_client).post(
            reverse("sos-activate"), {**LOCATION, "riskScore": 90, **extra}, format="json"
        )

    def test_first_sos_notifies_contacts(self):
        response = self.sos()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertFalse(response.data.get("deduplicated", False))
        self.assertEqual([m.to for m in mail.outbox], [["mira@example.test"]])

    def test_repeated_sos_is_deduplicated_not_dropped_or_blocked(self):
        first = self.sos()
        second = self.sos(latitude=19.5, longitude=73.0)
        third = self.sos(latitude=19.6, longitude=73.1)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertTrue(second.data["deduplicated"])
        self.assertEqual(second.data["alert_id"], first.data["alert_id"])
        self.assertEqual(third.data["alert_id"], first.data["alert_id"])
        self.assertEqual(EmergencyAlert.objects.filter(user=self.alice).count(), 1)
        self.assertEqual(len(mail.outbox), 1)  # contacts are not notified again
        alert = EmergencyAlert.objects.get()
        self.assertEqual((alert.latitude, alert.longitude), (19.6, 73.1))  # latest position kept

    def test_sos_after_the_window_notifies_again(self):
        self.sos()
        EmergencyAlert.objects.update(created_at=timezone.now() - timedelta(seconds=settings.SAFEHER_SOS_DEDUP_SECONDS + 5))
        again = self.sos()
        self.assertEqual(again.status_code, status.HTTP_201_CREATED)
        self.assertEqual(EmergencyAlert.objects.count(), 2)
        self.assertEqual(len(mail.outbox), 2)

    def test_deduplication_is_per_user(self):
        EmergencyContact.objects.create(user=self.bob, name="Sam", phone="+910000000002", email="sam@example.test")
        self.sos()
        bob = self.sos(client=self.client_for(self.bob))
        self.assertEqual(bob.status_code, status.HTTP_201_CREATED)
        self.assertEqual(sorted(addr for m in mail.outbox for addr in m.to), ["mira@example.test", "sam@example.test"])

    def test_deduplication_can_be_turned_off(self):
        with self.settings(SAFEHER_SOS_DEDUP_SECONDS=0):
            self.sos()
            self.assertEqual(self.sos().status_code, status.HTTP_201_CREATED)

    def test_a_resolved_alert_does_not_suppress_a_new_sos(self):
        self.sos()
        EmergencyAlert.objects.update(status="RESOLVED")
        self.assertEqual(self.sos().status_code, status.HTTP_201_CREATED)

    def test_normal_repeat_taps_are_never_rate_limited(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(sos="120/hour")):
            codes = {self.sos().status_code for _ in range(30)}
        self.assertEqual(codes, {200, 201})
        self.assertEqual(len(mail.outbox), 1)

    def test_extreme_abuse_returns_429_with_emergency_guidance(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(sos="3/hour")):
            for _ in range(3):
                self.sos()
            blocked = self.sos()
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("112", blocked.data["emergency_guidance"])
        self.assertGreater(int(blocked["Retry-After"]), 0)
        self.assertEqual(EmergencyAlert.objects.filter(user=self.alice).count(), 1)

    def test_throttle_on_one_user_does_not_block_another_users_sos(self):
        with self.settings(SAFEHER_THROTTLE_RATES=rates(sos="1/hour")):
            self.sos()
            self.assertEqual(self.sos().status_code, status.HTTP_429_TOO_MANY_REQUESTS)
            EmergencyContact.objects.create(user=self.bob, name="Sam", phone="+910000000002", email="sam@example.test")
            self.assertEqual(self.sos(client=self.client_for(self.bob)).status_code, status.HTTP_201_CREATED)

    def test_repeated_voice_triggers_do_not_spam_contacts(self):
        payload = {"text": "help", **LOCATION}
        first = self.alice_client.post(reverse("voice-detect"), payload, format="json")
        second = self.alice_client.post(reverse("voice-detect"), payload, format="json")
        self.assertTrue(first.data["sos_dispatched"])
        self.assertFalse(first.data["sos_deduplicated"])
        self.assertTrue(second.data["sos_dispatched"])
        self.assertTrue(second.data["sos_deduplicated"])
        self.assertEqual(len(mail.outbox), 1)
