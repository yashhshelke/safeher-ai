"""SOS workflow, alert and voice-trigger tests.

Every test runs with ``NoExternalCallsMixin``: e-mail goes to Django's
in-memory outbox, the network is blocked, and Resend / SMTP / Google Maps are
only reached through explicit mocks. No real alert, e-mail or SMS is sent.
"""
import logging
import unittest
from unittest import mock

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import EmergencyContact, User
from safeher_ai.testing import ExternalCallAttempted, NoExternalCallsMixin

from .models import EmergencyAlert, VoiceTrigger
from .services import process_voice

PASSWORD = "S3cure-pass-phrase"
SOS = {"latitude": 19.0176, "longitude": 72.8562, "sessionId": "s-1", "riskScore": 92}


class SosTestCase(NoExternalCallsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        # Failure-path tests log expected tracebacks; keep test output readable.
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.user = User.objects.create_user("asha", email="asha@example.test", password=PASSWORD)

    def contact(self, name="Mira", email="mira@example.test", primary=False, user=None, **extra):
        return EmergencyContact.objects.create(
            user=user or self.user, name=name, phone="+910000000002", email=email, is_primary=primary, **extra
        )


class SosActivationTests(SosTestCase):
    def test_anonymous_sos_records_alert_without_notifying_anyone(self):
        response = self.client.post(reverse("sos-activate"), SOS, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["alert_type"], "SOS")
        self.assertEqual(response.data["contacts_notified"], [])
        alert = EmergencyAlert.objects.get(pk=response.data["alert_id"])
        self.assertIsNone(alert.user)
        self.assertEqual(alert.risk_score, 92)
        self.assertEqual(len(mail.outbox), 0)

    def test_message_defaults_to_a_location_based_text(self):
        response = self.client.post(reverse("sos-activate"), SOS, format="json")
        self.assertIn("SOS ALERT", response.data["message"])
        self.assertEqual(response.data["location"]["label"], "(19.01760, 72.85620)")

    def test_custom_message_is_preserved(self):
        response = self.client.post(reverse("sos-activate"), {**SOS, "message": "Follow me"}, format="json")
        self.assertEqual(response.data["message"], "Follow me")

    def test_authenticated_sos_notifies_contacts_primary_first(self):
        self.contact("Zed", primary=False)
        self.contact("Mira", email="", primary=True)
        self.client.force_authenticate(self.user)
        response = self.client.post(reverse("sos-activate"), SOS, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        notified = response.data["contacts_notified"]
        self.assertEqual([c["contact"] for c in notified], ["Mira", "Zed"])
        self.assertTrue(all(c["channel"] in ("email", "simulated_sms") for c in notified))
        self.assertTrue(notified[0]["is_primary"])
        alert = EmergencyAlert.objects.get(pk=response.data["alert_id"])
        self.assertEqual(alert.user, self.user)
        self.assertEqual(len(alert.contacts_notified), 2)

    def test_email_goes_only_to_contacts_with_an_address(self):
        self.contact("Mira", email="mira@example.test")
        self.contact("NoMail", email="")
        self.client.force_authenticate(self.user)
        self.client.post(reverse("sos-activate"), SOS, format="json")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["mira@example.test"])
        self.assertIn("19.017600, 72.856200", message.body)
        self.assertIn("google.com/maps", message.body)

    def test_only_the_users_own_contacts_are_notified(self):
        other = User.objects.create_user("other", email="o@example.test", password=PASSWORD)
        self.contact("Mine", email="mine@example.test")
        self.contact("Theirs", email="theirs@example.test", user=other)
        self.client.force_authenticate(self.user)
        self.client.post(reverse("sos-activate"), SOS, format="json")
        self.assertEqual([m.to for m in mail.outbox], [["mine@example.test"]])

    def test_user_without_contacts_gets_a_fallback_email_to_themselves(self):
        self.client.force_authenticate(self.user)
        response = self.client.post(reverse("sos-activate"), SOS, format="json")
        self.assertEqual([m.to for m in mail.outbox], [["asha@example.test"]])
        self.assertEqual(len(response.data["contacts_notified"]), 1)

    def test_invalid_coordinates_do_not_create_an_alert(self):
        response = self.client.post(reverse("sos-activate"), {**SOS, "latitude": "north"}, format="json")
        self.assertGreaterEqual(response.status_code, 400)
        self.assertIn("error", response.data)
        self.assertEqual(EmergencyAlert.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)


class SosDeliveryFallbackTests(SosTestCase):
    """Provider paths. Every provider call is mocked."""

    def setUp(self):
        super().setUp()
        self.contact("Mira", email="mira@example.test")
        self.client.force_authenticate(self.user)

    def sos(self):
        return self.client.post(reverse("sos-activate"), SOS, format="json")

    @mock.patch("requests.post")
    def test_resend_is_used_when_configured(self, post):
        post.return_value = mock.Mock(status_code=200, json=lambda: {"id": "test-id"})
        with mock.patch.dict("os.environ", {"RESEND_API_KEY": "test-key-not-real"}):
            response = self.sos()
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], "https://api.resend.com/emails")
        self.assertEqual(post.call_args.kwargs["json"]["to"], ["mira@example.test"])
        result = response.data["contacts_notified"][0]
        self.assertTrue(result["delivered"])
        self.assertEqual(result["backend"], "resend_api")
        self.assertEqual(len(mail.outbox), 0)

    @mock.patch("requests.post")
    def test_resend_failure_falls_back_to_django_mail(self, post):
        post.return_value = mock.Mock(status_code=500, text="boom")
        with mock.patch.dict("os.environ", {"RESEND_API_KEY": "test-key-not-real"}):
            response = self.sos()
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(response.data["contacts_notified"][0]["delivered"])

    @mock.patch("alerts.services.EmailMultiAlternatives.send", side_effect=OSError("smtp down"))
    def test_email_failure_is_reported_and_alert_still_recorded(self, send):
        response = self.sos()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        result = response.data["contacts_notified"][0]
        self.assertFalse(result["delivered"])
        self.assertIn("smtp down", result["reason"])
        self.assertTrue(EmergencyAlert.objects.filter(pk=response.data["alert_id"]).exists())

    @mock.patch("utils.mail.send_via_smtp", return_value=1)
    @mock.patch("alerts.services.EmailMultiAlternatives.send", side_effect=OSError("smtp down"))
    def test_smtp_fallback_is_used_when_credentials_exist(self, send, smtp):
        with override_settings(EMAIL_HOST="smtp.test.invalid", EMAIL_HOST_USER="u", EMAIL_HOST_PASSWORD="p"):
            response = self.sos()
        smtp.assert_called_once()
        result = response.data["contacts_notified"][0]
        self.assertTrue(result["delivered"])
        self.assertEqual(result["backend"], "smtplib_fallback")

    def test_unmocked_network_access_fails_loudly(self):
        with mock.patch.dict("os.environ", {"RESEND_API_KEY": "test-key-not-real"}):
            response = self.sos()
        # Resend was attempted, the network guard blocked it, and the Django mail fallback was used.
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(response.data["contacts_notified"][0]["delivered"])
        with self.assertRaises(ExternalCallAttempted):
            import requests

            requests.get("https://example.test")


class AlertEndpointTests(SosTestCase):
    def test_alert_send_records_a_manual_alert(self):
        response = self.client.post(
            reverse("alert-send"), {"latitude": 19.0, "longitude": 72.8, "message": "Check on me"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["alert_type"], "MANUAL")
        self.assertEqual(len(mail.outbox), 0)

    def test_authenticated_user_lists_only_own_alerts(self):
        other = User.objects.create_user("other", password=PASSWORD)
        EmergencyAlert.objects.create(user=self.user, session_id="a", alert_type="SOS", latitude=0, longitude=0)
        EmergencyAlert.objects.create(user=other, session_id="b", alert_type="SOS", latitude=0, longitude=0)
        self.client.force_authenticate(self.user)
        response = self.client.get(reverse("alert-list"))
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["alerts"][0]["session_id"], "a")

    @unittest.expectedFailure
    def test_anonymous_user_cannot_list_other_peoples_alerts(self):
        # Known gap: alert_list returns every user's alerts to an unauthenticated
        # caller. Remove expectedFailure once the endpoint requires authentication.
        EmergencyAlert.objects.create(user=self.user, session_id="a", alert_type="SOS", latitude=0, longitude=0)
        response = self.client.get(reverse("alert-list"))
        self.assertEqual(response.data["count"], 0)


class VoiceTriggerTests(SosTestCase):
    def test_process_voice_ignores_unrelated_speech(self):
        result = process_voice(raw_text="what a lovely evening")
        self.assertFalse(result["triggered"])
        self.assertEqual(VoiceTrigger.objects.count(), 0)

    def test_exact_keyword_has_full_confidence(self):
        result = process_voice(raw_text="  SOS ")
        self.assertTrue(result["triggered"])
        self.assertEqual(result["keyword"], "sos")
        self.assertEqual(result["confidence"], 1.0)

    def test_embedded_keyword_has_lower_confidence_and_is_recorded(self):
        result = process_voice(raw_text="please help me now", session_id="v1")
        self.assertEqual(result["keyword"], "help")
        self.assertEqual(result["confidence"], 0.85)
        trigger = VoiceTrigger.objects.get(pk=result["trigger_id"])
        self.assertEqual(trigger.session_id, "v1")

    def test_hindi_keyword_is_detected(self):
        self.assertTrue(process_voice(raw_text="bachao bachao")["triggered"])

    def test_endpoint_requires_text(self):
        response = self.client.post(reverse("voice-detect"), {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_endpoint_without_location_does_not_dispatch_sos(self):
        response = self.client.post(reverse("voice-detect"), {"text": "help"}, format="json")
        self.assertTrue(response.data["triggered"])
        self.assertFalse(response.data["sos_dispatched"])
        self.assertEqual(EmergencyAlert.objects.count(), 0)

    def test_keyword_with_location_dispatches_sos_to_contacts(self):
        EmergencyContact.objects.create(user=self.user, name="Mira", phone="+910000000002", email="mira@example.test")
        self.client.force_authenticate(self.user)
        response = self.client.post(
            reverse("voice-detect"),
            {"text": "emergency", "latitude": 19.0, "longitude": 72.8, "sessionId": "v2"},
            format="json",
        )
        self.assertTrue(response.data["sos_dispatched"])
        alert = EmergencyAlert.objects.get(pk=response.data["sos_alert_id"])
        self.assertIn("emergency", alert.message)
        self.assertEqual([m.to for m in mail.outbox], [["mira@example.test"]])

    def test_non_keyword_with_location_does_not_dispatch(self):
        response = self.client.post(
            reverse("voice-detect"), {"text": "good morning", "latitude": 19.0, "longitude": 72.8}, format="json"
        )
        self.assertFalse(response.data["triggered"])
        self.assertFalse(response.data["sos_dispatched"])
        self.assertEqual(EmergencyAlert.objects.count(), 0)
