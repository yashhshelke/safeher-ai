"""Final security review regressions: logout revocation, rotation and error hygiene."""
import logging
from datetime import timedelta
from unittest import mock

import requests
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from accounts.models import User
from safeher_ai.testing import NoExternalCallsMixin
from tracking import google_maps

PASSWORD = "S3cure-pass-phrase"
FAKE_KEY = "AIzaSyTEST-not-a-real-key-000000000000"


class ReviewTestCase(NoExternalCallsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.alice = User.objects.create_user("alice", password=PASSWORD)
        self.bob = User.objects.create_user("bob", password=PASSWORD)

    def login(self, username="alice"):
        return APIClient().post(reverse("auth-login"), {"username": username, "password": PASSWORD}, format="json").data["tokens"]

    def refresh(self, token):
        return APIClient().post(reverse("token-refresh"), {"refresh": token}, format="json")

    def logout(self, token, client=None):
        return (client or APIClient()).post(reverse("auth-logout"), {"refresh": token}, format="json")


class LogoutTests(ReviewTestCase):
    def test_logout_revokes_the_refresh_token(self):
        tokens = self.login()
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        self.assertEqual(self.logout(tokens["refresh"], client).status_code, status.HTTP_200_OK)
        self.assertEqual(self.refresh(tokens["refresh"]).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_works_after_the_access_token_has_expired(self):
        # Regression: logout required a valid access token, so an expired session
        # could not revoke its refresh token.
        tokens = self.login()
        expired = AccessToken.for_user(self.alice)
        expired.set_exp(from_time=timezone.now() - timedelta(hours=3), lifetime=timedelta(hours=2))
        self.assertEqual(self.logout(tokens["refresh"]).status_code, status.HTTP_200_OK)
        self.assertEqual(self.refresh(tokens["refresh"]).status_code, status.HTTP_401_UNAUTHORIZED)

        # Sending the expired access token as well is rejected by authentication, which is why
        # the frontend sends logout requests without an Authorization header.
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {expired}")
        self.assertEqual(self.logout(self.login()["refresh"], client).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_revokes_the_latest_rotated_token_held_by_the_client(self):
        tokens = self.login()
        rotated = self.refresh(tokens["refresh"]).data["refresh"]
        # Rotation already blacklisted the original token.
        self.assertEqual(self.refresh(tokens["refresh"]).status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.logout(rotated).status_code, status.HTTP_200_OK)
        self.assertEqual(self.refresh(rotated).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_does_not_affect_other_sessions_or_users(self):
        first, second = self.login(), self.login()
        bob = self.login("bob")
        self.logout(first["refresh"])
        self.assertEqual(self.refresh(second["refresh"]).status_code, status.HTTP_200_OK)
        self.assertEqual(self.refresh(bob["refresh"]).status_code, status.HTTP_200_OK)

    def test_signed_in_user_cannot_revoke_someone_elses_token(self):
        bob = self.login("bob")
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.alice)}")
        self.assertEqual(self.logout(bob["refresh"], client).status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.refresh(bob["refresh"]).status_code, status.HTTP_200_OK)

    def test_invalid_tokens_get_a_generic_error(self):
        for token in ("garbage", str(AccessToken.for_user(self.alice))):
            response = self.logout(token)
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(response.data, {"error": "Invalid or expired refresh token."})
        self.assertEqual(self.logout("").status_code, status.HTTP_400_BAD_REQUEST)

    def test_logout_twice_is_rejected_without_leaking_details(self):
        tokens = self.login()
        self.logout(tokens["refresh"])
        response = self.logout(tokens["refresh"])
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertNotIn("blacklist", str(response.data).lower())

    def test_expired_refresh_token_cannot_be_used_to_log_out_or_refresh(self):
        token = RefreshToken.for_user(self.alice)
        token.set_exp(from_time=timezone.now() - timedelta(days=8), lifetime=timedelta(days=7))
        self.assertEqual(self.logout(str(token)).status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.refresh(str(token)).status_code, status.HTTP_401_UNAUTHORIZED)


class ConcurrentRefreshTests(ReviewTestCase):
    def test_a_rotated_refresh_token_can_only_be_used_once(self):
        # The frontend shares one refresh per tab so this never happens in normal use.
        # If two refreshes race (for example two tabs), the second must fail closed.
        tokens = self.login()
        first = self.refresh(tokens["refresh"])
        second = self.refresh(tokens["refresh"])
        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.refresh(first.data["refresh"]).status_code, status.HTTP_200_OK)


class ErrorHygieneTests(ReviewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.alice)

    def test_route_failures_never_echo_internal_errors_or_api_keys(self):
        boom = requests.ConnectionError(f"Max retries exceeded with url: /maps/api/directions/json?key={FAKE_KEY}")
        with mock.patch("routes.views.recommend_safe_routes", side_effect=boom), self.assertLogs("routes.views", "ERROR"):
            response = self.client.post(
                reverse("routes-safest"),
                {"origin": {"latitude": 19.0, "longitude": 72.8}, "destination": {"latitude": 19.1, "longitude": 72.9}},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertNotIn(FAKE_KEY, str(response.data))
        self.assertNotIn("Max retries", str(response.data))

    def test_route_input_errors_are_400_with_a_generic_message(self):
        response = self.client.post(
            reverse("routes-safest"), {"origin": {"latitude": "north"}, "destination": {}}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertNotIn("could not convert", str(response.data))

    def test_maps_request_failures_do_not_log_the_api_key(self):
        boom = requests.ConnectionError(f"failed: https://maps.googleapis.com/x?key={FAKE_KEY}")
        with mock.patch("tracking.google_maps.requests.get", side_effect=boom), self.assertLogs(
            "tracking.google_maps", "WARNING"
        ) as logs:
            self.assertIsNone(google_maps._get("https://maps.googleapis.com/x", {"key": FAKE_KEY}))
        self.assertNotIn(FAKE_KEY, "\n".join(logs.output))
        self.assertIn("ConnectionError", "\n".join(logs.output))

    def test_sos_failures_return_a_generic_error(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        with mock.patch("alerts.views.dispatch_sos", side_effect=RuntimeError(f"db password=hunter2 key={FAKE_KEY}")):
            response = self.client.post(reverse("sos-activate"), {"latitude": 19.0, "longitude": 72.8}, format="json")
        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertNotIn("hunter2", str(response.data))
        self.assertIn("emergency services", response.data["error"])

    def test_unknown_urls_and_errors_do_not_show_debug_pages(self):
        with self.settings(DEBUG=False):
            response = self.client.get("/api/does-not-exist/")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"Traceback", response.content)
        self.assertNotIn(b"SECRET_KEY", response.content)
