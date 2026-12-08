"""Agentic action engine decision rules and API tests."""
from django.test import SimpleTestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from safeher_ai.testing import NoExternalCallsMixin

from .engine import (
    ACTION_ALERT_AUTHORITIES,
    ACTION_INCREASE_MONITORING,
    ACTION_NOTIFY_CONTACTS,
    ACTION_RECOMMEND_SAFE_ROUTE,
    ACTION_SEND_SOS,
    ACTION_SHARE_LOCATION,
    AgenticEngine,
)
from .models import AgentAction


def plan(risk_score, **kwargs):
    return AgenticEngine().evaluate(
        risk_score=risk_score, risk_level="x", latitude=19.0, longitude=72.8, **kwargs
    )


def types(actions):
    return [a.action_type for a in actions]


class AgenticEngineTests(SimpleTestCase):
    def test_low_risk_only_monitors_or_does_nothing_urgent(self):
        actions = plan(10)
        for forbidden in (ACTION_SEND_SOS, ACTION_ALERT_AUTHORITIES, ACTION_NOTIFY_CONTACTS):
            self.assertNotIn(forbidden, types(actions))

    def test_medium_risk_shares_location_and_increases_monitoring(self):
        result = types(plan(31))
        self.assertIn(ACTION_SHARE_LOCATION, result)
        self.assertIn(ACTION_INCREASE_MONITORING, result)
        self.assertNotIn(ACTION_SEND_SOS, result)

    def test_high_risk_notifies_contacts_without_full_emergency(self):
        result = types(plan(71))
        self.assertIn(ACTION_NOTIFY_CONTACTS, result)
        self.assertNotIn(ACTION_SEND_SOS, result)
        self.assertNotIn(ACTION_ALERT_AUTHORITIES, result)

    def test_critical_risk_runs_full_emergency_plan(self):
        result = types(plan(85))
        for expected in (ACTION_SEND_SOS, ACTION_ALERT_AUTHORITIES, ACTION_NOTIFY_CONTACTS):
            self.assertIn(expected, result)

    def test_sos_flag_forces_full_emergency_even_at_low_score(self):
        self.assertIn(ACTION_SEND_SOS, types(plan(5, sos_triggered=True)))

    def test_threshold_boundaries(self):
        self.assertNotIn(ACTION_NOTIFY_CONTACTS, types(plan(70)))
        self.assertIn(ACTION_NOTIFY_CONTACTS, types(plan(71)))
        self.assertNotIn(ACTION_SEND_SOS, types(plan(84)))
        self.assertIn(ACTION_SEND_SOS, types(plan(85)))

    def test_actions_are_ordered_by_unique_priority(self):
        priorities = [a.priority for a in plan(90)]
        self.assertEqual(priorities, sorted(priorities))
        self.assertEqual(len(priorities), len(set(priorities)))

    def test_major_route_deviation_adds_safe_route_first(self):
        actions = plan(50, factors={"_route_deviation_km": 0.8})
        self.assertEqual(actions[0].action_type, ACTION_RECOMMEND_SAFE_ROUTE)
        self.assertEqual(actions[0].priority, 1)
        self.assertEqual([a.priority for a in actions], list(range(1, len(actions) + 1)))

    def test_minor_deviation_or_low_risk_does_not_add_safe_route(self):
        self.assertNotIn(ACTION_RECOMMEND_SAFE_ROUTE, types(plan(50, factors={"_route_deviation_km": 0.3})))
        self.assertNotIn(ACTION_RECOMMEND_SAFE_ROUTE, types(plan(10, factors={"_route_deviation_km": 2.0})))


class AgentApiTests(NoExternalCallsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(User.objects.create_user("scout", password="S3cure-pass-phrase"))

    def test_trigger_persists_the_decided_actions(self):
        response = self.client.post(
            reverse("agent-trigger"),
            {"riskScore": 90, "riskLevel": "High", "latitude": 19.0, "longitude": 72.8, "sessionId": "s"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["actions_count"], len(response.data["actions"]))
        self.assertEqual(AgentAction.objects.count(), response.data["actions_count"])
        self.assertIn(ACTION_SEND_SOS, [a["action_type"] for a in response.data["actions"]])

    def test_trigger_with_sos_flag_runs_emergency_plan(self):
        response = self.client.post(
            reverse("agent-trigger"), {"riskScore": 0, "sosTriggered": True}, format="json"
        )
        self.assertIn(ACTION_SEND_SOS, [a["action_type"] for a in response.data["actions"]])

    def test_trigger_records_the_authenticated_user(self):
        user = User.objects.create_user("asha", password="S3cure-pass-phrase")
        self.client.force_authenticate(user)
        self.client.post(reverse("agent-trigger"), {"riskScore": 90}, format="json")
        self.assertTrue(AgentAction.objects.filter(user=user).exists())

    def test_action_history_only_shows_own_actions_to_authenticated_users(self):
        alice = User.objects.create_user("alice", password="S3cure-pass-phrase")
        bob = User.objects.create_user("bob", password="S3cure-pass-phrase")
        for user in (alice, bob):
            AgentAction.objects.create(
                user=user, session_id="s", action_type=ACTION_SHARE_LOCATION, status="EXECUTED",
                risk_score=50, risk_level="Medium", reason="r", payload={},
            )
        self.client.force_authenticate(alice)
        response = self.client.get(reverse("agent-actions"))
        self.assertEqual(response.data["count"], 1)
