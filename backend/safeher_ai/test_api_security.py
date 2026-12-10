"""Security regression tests for API authentication and authorization.

Two independent users (Alice and Bob) exercise every private endpoint with real
JWT bearer tokens. External services are never contacted: the network is
blocked, e-mail goes to the in-memory outbox and Google Maps is mocked.
"""
import logging
from datetime import timedelta
from unittest import mock

import jwt
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from accounts.models import EmergencyContact, User
from agents.models import AgentAction
from alerts.models import EmergencyAlert
from safeher_ai.testing import NoExternalCallsMixin
from tracking.models import LocationLog, RiskAnalysis

PASSWORD = "S3cure-pass-phrase"
LOCATION = {"latitude": 19.0176, "longitude": 72.8562}

# (method, url name, url args) for every endpoint that handles private data.
PRIVATE_ENDPOINTS = [
    ("get", "risk", []),
    ("post", "start-tracking", []),
    ("post", "location", []),
    ("get", "risk-history", []),
    ("post", "risk-analyze", []),
    ("post", "location-log", []),
    ("get", "location-history", []),
    ("get", "safe-zones", []),
    ("post", "sos-activate", []),
    ("post", "alert-send", []),
    ("get", "alert-list", []),
    ("post", "voice-detect", []),
    ("post", "agent-trigger", []),
    ("get", "agent-actions", []),
    ("post", "routes-safest", []),
    ("get", "routes-nearby-safe-places", []),
    ("get", "routes-geocode", []),
    ("get", "auth-profile", []),
    ("put", "auth-profile", []),
    ("get", "contacts", []),
    ("post", "contacts", []),
    ("get", "emergency-contacts", []),
    ("put", "contact-detail", [1]),
    ("delete", "contact-detail", [1]),
    ("put", "emergency-contact-detail", [1]),
    ("delete", "emergency-contact-detail", [1]),
]


def bearer(client, user):
    token = AccessToken.for_user(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


class SecurityTestCase(NoExternalCallsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.alice = User.objects.create_user("alice", email="alice@example.test", password=PASSWORD)
        self.bob = User.objects.create_user("bob", email="bob@example.test", password=PASSWORD)
        self.alice_client = bearer(APIClient(), self.alice)
        self.bob_client = bearer(APIClient(), self.bob)
        self.anon = APIClient()

        patcher = mock.patch("tracking.views.gmap")
        gmap = patcher.start()
        self.addCleanup(patcher.stop)
        gmap.reverse_geocode.return_value = "Mock Street"
        gmap.classify_area_type.return_value = "normal"
        gmap.nearby_safe_places.return_value = []
        gmap._is_configured.return_value = False

    def call(self, client, method, name, args=(), data=None):
        return getattr(client, method)(reverse(name, args=list(args)), data or {}, format="json")


class AnonymousAccessTests(SecurityTestCase):
    def test_every_private_endpoint_rejects_anonymous_requests(self):
        for method, name, args in PRIVATE_ENDPOINTS:
            with self.subTest(endpoint=f"{method.upper()} {name}"):
                response = self.call(self.anon, method, name, args)
                self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_public_endpoints_remain_public(self):
        # Logout is public by design: the refresh token itself is the credential.
        self.assertEqual(self.anon.post(reverse("auth-logout"), {}, format="json").status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.anon.get(reverse("routes-maps-status")).status_code, status.HTTP_200_OK)
        register = self.anon.post(
            reverse("auth-register"),
            {"username": "carol", "password": PASSWORD, "password_confirm": PASSWORD},
            format="json",
        )
        self.assertEqual(register.status_code, status.HTTP_201_CREATED)
        login = self.anon.post(reverse("auth-login"), {"username": "carol", "password": PASSWORD}, format="json")
        self.assertEqual(login.status_code, status.HTTP_200_OK)
        refresh = self.anon.post(reverse("token-refresh"), {"refresh": login.data["tokens"]["refresh"]}, format="json")
        self.assertEqual(refresh.status_code, status.HTTP_200_OK)

    def test_anonymous_sos_creates_no_alert_and_sends_nothing(self):
        response = self.call(self.anon, "post", "sos-activate", data=LOCATION)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(EmergencyAlert.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_anonymous_cannot_list_anyones_alerts(self):
        # Regression: this used to return every user's alerts to an unauthenticated caller.
        EmergencyAlert.objects.create(user=self.alice, session_id="a", alert_type="SOS", latitude=0, longitude=0)
        response = self.call(self.anon, "get", "alert-list")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertNotIn("alerts", response.data)

    def test_anonymous_cannot_read_location_or_risk_history(self):
        LocationLog.objects.create(user=self.alice, session_id="a", latitude=1, longitude=2)
        for name in ("location-history", "risk-history", "agent-actions", "risk"):
            with self.subTest(name=name):
                self.assertEqual(self.call(self.anon, "get", name).status_code, status.HTTP_401_UNAUTHORIZED)


class TokenValidationTests(SecurityTestCase):
    def get_profile(self, token):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client.get(reverse("auth-profile"))

    def test_valid_token_is_accepted(self):
        self.assertEqual(self.get_profile(AccessToken.for_user(self.alice)).status_code, status.HTTP_200_OK)

    def test_expired_token_is_rejected(self):
        token = AccessToken.for_user(self.alice)
        token.set_exp(from_time=timezone.now() - timedelta(hours=3), lifetime=timedelta(hours=2))
        response = self.get_profile(token)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_expired_token_is_rejected_on_every_private_endpoint(self):
        token = AccessToken.for_user(self.alice)
        token.set_exp(from_time=timezone.now() - timedelta(hours=3), lifetime=timedelta(hours=2))
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        for method, name, args in PRIVATE_ENDPOINTS:
            with self.subTest(endpoint=f"{method.upper()} {name}"):
                self.assertEqual(self.call(client, method, name, args).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_tampered_token_is_rejected(self):
        token = str(AccessToken.for_user(self.alice))
        header, payload, signature = token.split(".")
        forged = ".".join([header, payload, signature[:-4] + ("AAAA" if not signature.endswith("AAAA") else "BBBB")])
        self.assertEqual(self.get_profile(forged).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_token_signed_with_another_key_is_rejected(self):
        claims = dict(AccessToken.for_user(self.alice).payload)
        foreign = jwt.encode(claims, "an-attacker-key-that-is-long-enough-123456", algorithm="HS256")
        self.assertEqual(self.get_profile(foreign).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_refresh_token_cannot_be_used_as_an_access_token(self):
        refresh = RefreshToken.for_user(self.alice)
        self.assertEqual(self.get_profile(refresh).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_garbage_and_wrong_scheme_are_rejected(self):
        self.assertEqual(self.get_profile("not-a-jwt").status_code, status.HTTP_401_UNAUTHORIZED)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {AccessToken.for_user(self.alice)}")
        self.assertEqual(client.get(reverse("auth-profile")).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_token_of_a_deactivated_user_is_rejected(self):
        token = AccessToken.for_user(self.alice)
        User.objects.filter(pk=self.alice.pk).update(is_active=False)
        self.assertEqual(self.get_profile(token).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_token_of_a_deleted_user_is_rejected(self):
        token = AccessToken.for_user(self.alice)
        self.alice.delete()
        self.assertEqual(self.get_profile(token).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_expired_refresh_token_cannot_mint_new_access_tokens(self):
        refresh = RefreshToken.for_user(self.alice)
        refresh.set_exp(from_time=timezone.now() - timedelta(days=8), lifetime=timedelta(days=7))
        response = self.anon.post(reverse("token-refresh"), {"refresh": str(refresh)}, format="json")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class CrossUserIsolationTests(SecurityTestCase):
    """Alice creates private data through the API; Bob must never see or touch it."""

    def setUp(self):
        super().setUp()
        self.call(self.alice_client, "post", "risk-analyze", data={"location": LOCATION, "sessionId": "alice-s", "hourOfDay": 22})
        self.call(self.alice_client, "post", "location-log", data={"location": LOCATION, "sessionId": "alice-s"})
        self.call(self.alice_client, "post", "alert-send", data={**LOCATION, "message": "alice only"})
        self.call(self.alice_client, "post", "agent-trigger", data={"riskScore": 90, "sessionId": "alice-s"})
        self.call(self.alice_client, "post", "start-tracking", data={"demoNight": True, "demoIsolated": True})
        self.alice_contact = EmergencyContact.objects.create(
            user=self.alice, name="Alice Friend", phone="+910000000001", email="friend@example.test"
        )

    def test_alice_sees_her_own_records(self):
        self.assertEqual(self.call(self.alice_client, "get", "risk-history").data["count"], 1)
        self.assertEqual(self.call(self.alice_client, "get", "location-history").data["count"], 1)
        self.assertEqual(self.call(self.alice_client, "get", "alert-list").data["count"], 1)
        self.assertGreater(self.call(self.alice_client, "get", "agent-actions").data["count"], 0)

    def test_bob_sees_none_of_alices_records(self):
        self.assertEqual(self.call(self.bob_client, "get", "risk-history").data["count"], 0)
        self.assertEqual(self.call(self.bob_client, "get", "location-history").data["count"], 0)
        self.assertEqual(self.call(self.bob_client, "get", "alert-list").data["count"], 0)
        self.assertEqual(self.call(self.bob_client, "get", "agent-actions").data["count"], 0)

    def test_bob_cannot_read_alices_legacy_tracking_state(self):
        alice_state = self.call(self.alice_client, "get", "risk").data
        bob_state = self.call(self.bob_client, "get", "risk").data
        self.assertNotEqual(alice_state["sessionId"], "idle")
        self.assertEqual(bob_state["sessionId"], "idle")

    def test_bobs_tracking_does_not_overwrite_alices_state(self):
        before = self.call(self.alice_client, "get", "risk").data
        self.call(self.bob_client, "post", "start-tracking", data={})
        self.assertEqual(self.call(self.alice_client, "get", "risk").data, before)

    def test_history_limit_does_not_widen_the_scope(self):
        response = self.bob_client.get(reverse("location-history"), {"limit": 500})
        self.assertEqual(response.data["count"], 0)

    def test_bob_cannot_modify_or_delete_alices_contact(self):
        for name in ("contact-detail", "emergency-contact-detail"):
            with self.subTest(name=name):
                put = self.call(self.bob_client, "put", name, [self.alice_contact.pk], {"name": "Hijacked"})
                delete = self.call(self.bob_client, "delete", name, [self.alice_contact.pk])
                self.assertEqual(put.status_code, status.HTTP_404_NOT_FOUND)
                self.assertEqual(delete.status_code, status.HTTP_404_NOT_FOUND)
        self.alice_contact.refresh_from_db()
        self.assertEqual(self.alice_contact.name, "Alice Friend")

    def test_bob_cannot_list_alices_contacts(self):
        self.assertEqual(self.call(self.bob_client, "get", "contacts").data["count"], 0)

    def test_bobs_sos_never_notifies_alices_contacts(self):
        EmergencyContact.objects.create(user=self.bob, name="Bob Friend", phone="+910000000002", email="bobfriend@example.test")
        response = self.call(self.bob_client, "post", "sos-activate", data=LOCATION)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        recipients = [addr for m in mail.outbox for addr in m.to]
        self.assertEqual(recipients, ["bobfriend@example.test"])
        self.assertNotIn("friend@example.test", recipients)
        self.assertEqual(EmergencyAlert.objects.get(pk=response.data["alert_id"]).user, self.bob)

    def test_bob_cannot_change_alices_profile(self):
        response = self.call(self.bob_client, "put", "auth-profile", data={"email": "bob-new@example.test"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "alice@example.test")
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.email, "bob-new@example.test")


class IdentitySpoofingTests(SecurityTestCase):
    """The owner of a record always comes from the token, never from the payload."""

    def spoof(self):
        return {
            "user": self.alice.pk,
            "user_id": self.alice.pk,
            "userId": self.alice.pk,
            "username": "alice",
            "owner": self.alice.pk,
        }

    def test_records_are_owned_by_the_authenticated_user_despite_spoofed_ids(self):
        payload = {**self.spoof(), "location": LOCATION, "sessionId": "x", "riskScore": 50}
        self.call(self.bob_client, "post", "risk-analyze", data=payload)
        self.call(self.bob_client, "post", "location-log", data=payload)
        self.call(self.bob_client, "post", "alert-send", data={**payload, **LOCATION})
        self.call(self.bob_client, "post", "agent-trigger", data={**payload, "riskScore": 90})
        sos = self.call(self.bob_client, "post", "sos-activate", data={**payload, **LOCATION})
        voice = self.call(self.bob_client, "post", "voice-detect", data={**payload, **LOCATION, "text": "help"})

        self.assertEqual(sos.status_code, status.HTTP_201_CREATED)
        self.assertEqual(voice.status_code, status.HTTP_200_OK)
        for model in (RiskAnalysis, LocationLog, EmergencyAlert, AgentAction):
            with self.subTest(model=model.__name__):
                self.assertTrue(model.objects.exists())
                self.assertFalse(model.objects.filter(user=self.alice).exists())
                self.assertFalse(model.objects.filter(user__isnull=True).exists())

    def test_spoofed_ids_do_not_expose_alices_history(self):
        LocationLog.objects.create(user=self.alice, session_id="a", latitude=1, longitude=2)
        response = self.bob_client.get(reverse("location-history"), {"user": self.alice.pk, "user_id": self.alice.pk})
        self.assertEqual(response.data["count"], 0)

    def test_session_id_collision_does_not_expose_other_users_records(self):
        RiskAnalysis.objects.create(
            user=self.alice, session_id="shared", risk_score=10, safety_score=90, risk_level="Low",
            latitude=1, longitude=2, label="", factors={}, alert_triggered=False,
        )
        response = self.bob_client.get(reverse("risk-history"), {"sessionId": "shared", "session_id": "shared"})
        self.assertEqual(response.data["count"], 0)

    def test_profile_update_cannot_change_identity_fields(self):
        self.call(
            self.bob_client, "patch", "auth-profile",
            data={"id": self.alice.pk, "username": "alice", "is_verified": True, "is_staff": True, "is_superuser": True},
        )
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.username, "bob")
        self.assertFalse(self.bob.is_verified)
        self.assertFalse(self.bob.is_staff)
        self.assertFalse(self.bob.is_superuser)

    def test_registration_cannot_grant_privileges(self):
        response = self.anon.post(
            reverse("auth-register"),
            {
                "username": "mallory", "password": PASSWORD, "password_confirm": PASSWORD,
                "is_staff": True, "is_superuser": True, "is_verified": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        mallory = User.objects.get(username="mallory")
        self.assertFalse(mallory.is_staff or mallory.is_superuser or mallory.is_verified)

    def test_contact_creation_ignores_a_supplied_owner(self):
        response = self.call(
            self.bob_client, "post", "contacts", data={"name": "X", "phone": "+910000000009", "user": self.alice.pk}
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(EmergencyContact.objects.get(pk=response.data["id"]).user, self.bob)


class AuthorizedAccessStillWorksTests(SecurityTestCase):
    def test_signed_in_user_can_use_every_core_workflow(self):
        risk = self.call(self.alice_client, "post", "risk-analyze", data={"location": LOCATION, "sosTriggered": True})
        self.assertEqual(risk.status_code, status.HTTP_200_OK)
        self.assertTrue(risk.data["alert_triggered"])
        self.assertEqual(self.call(self.alice_client, "post", "location-log", data={"location": LOCATION}).status_code, 201)
        self.assertEqual(self.call(self.alice_client, "post", "sos-activate", data=LOCATION).status_code, 201)
        self.assertEqual(self.call(self.alice_client, "post", "alert-send", data=LOCATION).status_code, 201)
        self.assertEqual(self.call(self.alice_client, "post", "agent-trigger", data={"riskScore": 90}).status_code, 200)
        self.assertEqual(self.call(self.alice_client, "get", "auth-profile").status_code, 200)
        self.assertEqual(self.call(self.alice_client, "get", "risk").status_code, 200)
        self.assertEqual(self.call(self.alice_client, "get", "risk-history").data["count"], 1)

    def test_login_flow_produces_a_token_that_works(self):
        login = self.anon.post(reverse("auth-login"), {"username": "alice", "password": PASSWORD}, format="json")
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['tokens']['access']}")
        self.assertEqual(client.get(reverse("auth-profile")).data["username"], "alice")

    def test_refreshed_access_token_works(self):
        login = self.anon.post(reverse("auth-login"), {"username": "alice", "password": PASSWORD}, format="json")
        refreshed = self.anon.post(reverse("token-refresh"), {"refresh": login.data["tokens"]["refresh"]}, format="json")
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {refreshed.data['access']}")
        self.assertEqual(client.get(reverse("auth-profile")).status_code, status.HTTP_200_OK)

    def test_owner_can_update_and_delete_their_own_contact(self):
        created = self.call(self.alice_client, "post", "contacts", data={"name": "Friend", "phone": "+910000000003"})
        pk = created.data["id"]
        self.assertEqual(self.call(self.alice_client, "put", "contact-detail", [pk], {"name": "Friend 2"}).status_code, 200)
        self.assertEqual(self.call(self.alice_client, "delete", "contact-detail", [pk]).status_code, 200)
        self.assertFalse(EmergencyContact.objects.filter(pk=pk).exists())

    def test_sos_notifies_the_callers_own_contacts_only_through_mocked_delivery(self):
        EmergencyContact.objects.create(user=self.alice, name="F", phone="+910000000004", email="f@example.test")
        response = self.call(self.alice_client, "post", "sos-activate", data=LOCATION)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual([m.to for m in mail.outbox], [["f@example.test"]])
