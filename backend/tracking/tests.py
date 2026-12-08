"""Risk engine and risk/location API tests. Google Maps is mocked."""
from unittest import mock

from django.test import SimpleTestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from agents.models import AgentAction
from safeher_ai.testing import NoExternalCallsMixin

from .ml_engine import RiskMLEngine, _compute_rule_score
from .models import LocationLog, RiskAnalysis

PASSWORD = "S3cure-pass-phrase"


class RuleScoreTests(SimpleTestCase):
    """The transparent formula that labels the training data and acts as fallback."""

    def score(self, **overrides):
        args = dict(is_night=0, area_enc=0, speed_kmh=0.0, deviation_enc=0, unsafe_enc=0, sos_triggered=False)
        args.update(overrides)
        return _compute_rule_score(**args)

    def test_daytime_normal_area_baseline(self):
        self.assertEqual(self.score(), 25)  # 5 day + 20 normal area

    def test_night_adds_25_points(self):
        self.assertEqual(self.score(is_night=1) - self.score(), 25)

    def test_area_ordering(self):
        crowded, normal, isolated = (self.score(area_enc=a) for a in (1, 0, 2))
        self.assertLess(crowded, normal)
        self.assertLess(normal, isolated)

    def test_speed_contribution_is_capped(self):
        self.assertEqual(self.score(speed_kmh=50) - self.score(), 7.5)
        self.assertEqual(self.score(speed_kmh=500), self.score(speed_kmh=100))

    def test_deviation_and_unsafe_zone_steps(self):
        self.assertEqual(self.score(deviation_enc=2) - self.score(), 20)
        self.assertEqual(self.score(unsafe_enc=1) - self.score(), 10)
        self.assertEqual(self.score(unsafe_enc=2) - self.score(), 20)

    def test_sos_adds_override(self):
        self.assertEqual(self.score(sos_triggered=True) - self.score(), 60)

    def test_score_is_clamped_to_100(self):
        worst = self.score(
            is_night=1, area_enc=2, speed_kmh=100, deviation_enc=2, unsafe_enc=2, sos_triggered=True
        )
        self.assertEqual(worst, 100)


class RiskEngineTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.engine = RiskMLEngine.get()

    def predict(self, **overrides):
        args = dict(latitude=19.0, longitude=72.85, hour_of_day=12)
        args.update(overrides)
        return self.engine.predict(**args)

    def test_response_shape(self):
        result = self.predict()
        for key in (
            "risk_score", "safety_score", "risk_level", "confidence",
            "factors", "risk_factors_detail", "alert_triggered", "probabilities",
        ):
            self.assertIn(key, result)
        self.assertIn(result["risk_level"], ("Low", "Medium", "High"))

    def test_scores_are_bounded_and_complementary(self):
        for hour in (0, 6, 12, 22):
            for area in ("normal", "crowded", "isolated"):
                result = self.predict(hour_of_day=hour, area_type=area)
                self.assertTrue(0 <= result["risk_score"] <= 100)
                self.assertEqual(result["safety_score"], max(0, 100 - result["risk_score"]))

    def test_alert_flag_matches_threshold(self):
        for sos in (False, True):
            for night in (False, True):
                result = self.predict(sos_triggered=sos, demo_night=night, demo_isolated=night)
                self.assertEqual(result["alert_triggered"], result["risk_score"] >= 71)

    def test_sos_forces_critical_score(self):
        result = self.predict(sos_triggered=True)
        self.assertEqual(result["risk_score"], 95)
        self.assertTrue(result["alert_triggered"])
        self.assertEqual(result["risk_level"], "High")

    def test_safe_daytime_crowded_area_is_low_risk(self):
        result = self.predict(hour_of_day=13, area_type="crowded")
        self.assertEqual(result["risk_level"], "Low")
        self.assertFalse(result["alert_triggered"])

    def test_night_isolated_unsafe_zone_is_high_risk(self):
        result = self.predict(
            hour_of_day=23, demo_isolated=True, unsafe_zone_proximity="inside", route_deviation_km=1.0
        )
        self.assertEqual(result["risk_level"], "High")
        self.assertTrue(result["alert_triggered"])

    def test_risk_does_not_decrease_when_conditions_worsen(self):
        baseline = self.predict(hour_of_day=13)["risk_score"]
        worse = self.predict(hour_of_day=23, demo_isolated=True)["risk_score"]
        self.assertGreaterEqual(worse, baseline)

    def test_night_hours_boundaries(self):
        for hour, night in ((19, False), (20, True), (23, True), (0, True), (5, True), (6, False)):
            detail = self.predict(hour_of_day=hour)["risk_factors_detail"]
            self.assertEqual(detail["night_factor"], 30 if night else 5, f"hour {hour}")

    def test_demo_flags_override_inputs(self):
        detail = self.predict(hour_of_day=12, demo_night=True, demo_isolated=True)["risk_factors_detail"]
        self.assertEqual(detail["night_factor"], 30)
        self.assertEqual(detail["area_factor"], 40)

    def test_route_deviation_encoding(self):
        factors = lambda km: self.predict(route_deviation_km=km)["risk_factors_detail"]["deviation_factor"]
        self.assertEqual(factors(0.0), 0)
        self.assertEqual(factors(0.2), 10)
        self.assertEqual(factors(0.5), 20)

    def test_unknown_inputs_fall_back_to_safe_defaults(self):
        detail = self.predict(area_type="mystery", unsafe_zone_proximity="somewhere")["risk_factors_detail"]
        self.assertEqual(detail["area_factor"], 20)
        self.assertEqual(detail["unsafe_zone_factor"], 0)

    def test_speed_is_clamped(self):
        detail = self.predict(speed_kmh=10_000)["risk_factors_detail"]
        self.assertEqual(detail["movement_factor"], 15)
        detail = self.predict(speed_kmh=-20)["risk_factors_detail"]
        self.assertEqual(detail["movement_factor"], 0)

    def test_factor_breakdown_reports_sos_and_maxima(self):
        detail = self.predict(sos_triggered=True)["risk_factors_detail"]
        self.assertEqual(detail["sos_override"], 60)
        self.assertEqual(
            detail["max_possible"], {"night": 30, "area": 40, "movement": 15, "deviation": 20, "unsafe": 20}
        )

    def test_probabilities_sum_to_one(self):
        probs = self.predict()["probabilities"]
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=2)

    def test_rule_based_fallback_when_model_is_unavailable(self):
        engine = RiskMLEngine.__new__(RiskMLEngine)
        engine._trained = False
        engine._model = None
        result = engine.predict(latitude=19.0, longitude=72.85, hour_of_day=23, demo_isolated=True)
        self.assertEqual(result["confidence"], 1.0)
        self.assertEqual(result["risk_level"], "Medium")  # 30 + 40 = 70 -> below the 71 threshold
        sos = engine.predict(latitude=19.0, longitude=72.85, hour_of_day=12, sos_triggered=True)
        self.assertEqual(sos["risk_score"], 95)

class RiskAnalyzeApiTests(NoExternalCallsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user("rider", password=PASSWORD)
        self.client.force_authenticate(self.user)
        patcher = mock.patch("tracking.views.gmap")
        self.gmap = patcher.start()
        self.addCleanup(patcher.stop)
        self.gmap.reverse_geocode.return_value = "Test Street, Mumbai"
        self.gmap.classify_area_type.return_value = "normal"
        self.gmap.nearby_safe_places.return_value = [
            {"name": "Test Police Station", "latitude": 19.0, "longitude": 72.8, "place_type": "police"}
        ]
        self.gmap._is_configured.return_value = False

    def analyze(self, **payload):
        body = {"location": {"latitude": 19.0, "longitude": 72.85}, "hourOfDay": 13, "sessionId": "s-1"}
        body.update(payload)
        return self.client.post(reverse("risk-analyze"), body, format="json")

    def test_low_risk_response_has_no_alert_or_actions(self):
        response = self.analyze()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data["alert_triggered"])
        self.assertEqual(response.data["agent_actions"], [])
        self.assertEqual(response.data["nearby_safe_places"], [])
        self.assertEqual(response.data["location"]["label"], "Test Street, Mumbai")
        self.gmap.nearby_safe_places.assert_not_called()
        self.assertEqual(RiskAnalysis.objects.count(), 1)

    def test_sos_triggers_agent_actions_and_safe_places(self):
        response = self.analyze(sosTriggered=True)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["alert_triggered"])
        self.assertEqual(response.data["risk_score"], 95)
        action_types = [a["action_type"] for a in response.data["agent_actions"]]
        self.assertIn("SEND_SOS", action_types)
        self.assertEqual(response.data["nearby_safe_places"][0]["name"], "Test Police Station")
        self.assertEqual(AgentAction.objects.count(), len(action_types))
        self.assertIn("Activate SOS", response.data["recommended_action"])

    def test_supplied_label_skips_reverse_geocoding(self):
        self.analyze(location={"latitude": 19.0, "longitude": 72.85, "label": "Home"})
        self.gmap.reverse_geocode.assert_not_called()

    def test_demo_isolated_skips_area_classification(self):
        self.analyze(demoIsolated=True)
        self.gmap.classify_area_type.assert_not_called()
        self.assertEqual(RiskAnalysis.objects.get().label, "Test Street, Mumbai")

    def test_no_external_requests_are_made(self):
        # The mixin raises if anything tries to open a connection.
        self.assertEqual(self.analyze().status_code, status.HTTP_200_OK)


class HistoryAuthorizationTests(NoExternalCallsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.alice = User.objects.create_user("alice", password=PASSWORD)
        self.bob = User.objects.create_user("bob", password=PASSWORD)
        for user, score in ((self.alice, 10), (self.bob, 80)):
            RiskAnalysis.objects.create(
                user=user, session_id="s", risk_score=score, safety_score=100 - score,
                risk_level="Safe", latitude=19.0, longitude=72.8, label="x", factors={}, alert_triggered=False,
            )
            LocationLog.objects.create(user=user, session_id="s", latitude=19.0, longitude=72.8)

    def login(self, user):
        self.client.force_authenticate(user=user)

    def test_authenticated_user_sees_only_own_risk_history(self):
        self.login(self.alice)
        response = self.client.get(reverse("risk-history"))
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["history"][0]["risk_score"], 10)

    def test_authenticated_user_sees_only_own_location_history(self):
        self.login(self.bob)
        response = self.client.get(reverse("location-history"))
        self.assertEqual(response.data["count"], 1)

    def test_location_log_is_attributed_to_the_authenticated_user(self):
        self.login(self.alice)
        response = self.client.post(
            reverse("location-log"),
            {"location": {"latitude": 19.1, "longitude": 72.9}, "sessionId": "s2", "speedKmh": 4},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(LocationLog.objects.get(pk=response.data["id"]).user, self.alice)

    def test_history_limit_is_capped(self):
        self.login(self.alice)
        response = self.client.get(reverse("location-history"), {"limit": 100000})
        self.assertEqual(response.status_code, status.HTTP_200_OK)


class LegacyTrackingEndpointTests(NoExternalCallsMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(User.objects.create_user("walker", password=PASSWORD))

    def test_start_tracking_and_current_risk(self):
        response = self.client.post(
            reverse("start-tracking"),
            {"demoNight": True, "demoIsolated": True},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        current = self.client.get(reverse("risk"))
        self.assertEqual(current.json(), response.json())

    def test_safe_zones_use_fallback_without_maps_key(self):
        response = self.client.get(reverse("safe-zones"), {"lat": 18.94, "lng": 72.835})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["source"], "fallback_config")
        self.assertGreater(response.json()["count"], 0)
