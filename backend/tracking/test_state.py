"""Persistence, concurrency, freshness, retention and isolation of tracking state."""
import io
import threading
from datetime import timedelta

from django.core.management import call_command
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from safeher_ai.testing import NoExternalCallsMixin

from .models import LocationLog, RiskAnalysis, TrackingState
from .state import clear_state, get_state, set_state

PASSWORD = "S3cure-pass-phrase"


def snapshot(session="s", score=10, stamp="2026-01-01T10:00:00+00:00", **extra):
    return {
        "sessionId": session, "riskScore": score, "safetyScore": 100 - score, "status": "Safe",
        "alertTriggered": False, "timestamp": stamp, **extra,
    }


class PersistenceTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user("alice", password=PASSWORD)
        self.bob = User.objects.create_user("bob", password=PASSWORD)

    def test_idle_state_for_a_user_who_never_tracked(self):
        state = get_state(self.alice)
        self.assertEqual(state["sessionId"], "idle")
        self.assertFalse(state["stale"])
        self.assertIsNone(state["ageSeconds"])
        self.assertEqual(state["updatedAt"], "")

    def test_state_is_written_to_the_database_and_read_back(self):
        set_state(self.alice, snapshot("walk-1", 42))
        row = TrackingState.objects.get(user=self.alice)
        self.assertEqual(row.state["sessionId"], "walk-1")
        # A fresh read has no in-process cache to lean on, so this is what another
        # worker, or the same worker after a restart, would see.
        self.assertEqual(get_state(self.alice)["riskScore"], 42)

    def test_one_row_per_user_and_version_counts_writes(self):
        for score in (10, 20, 30):
            set_state(self.alice, snapshot(score=score, stamp=f"2026-01-01T10:00:0{score // 10}+00:00"))
        self.assertEqual(TrackingState.objects.filter(user=self.alice).count(), 1)
        self.assertEqual(TrackingState.objects.get(user=self.alice).version, 3)
        self.assertEqual(get_state(self.alice)["riskScore"], 30)

    def test_older_snapshot_does_not_overwrite_a_newer_one(self):
        set_state(self.alice, snapshot(score=80, stamp="2026-01-01T10:00:09+00:00"))
        set_state(self.alice, snapshot(score=5, stamp="2026-01-01T10:00:01+00:00"))
        self.assertEqual(get_state(self.alice)["riskScore"], 80)

    def test_users_are_isolated(self):
        set_state(self.alice, snapshot("alice-walk", 70))
        self.assertEqual(get_state(self.bob)["sessionId"], "idle")
        set_state(self.bob, snapshot("bob-walk", 15))
        self.assertEqual(get_state(self.alice)["sessionId"], "alice-walk")
        clear_state(self.bob)
        self.assertEqual(get_state(self.bob)["sessionId"], "idle")
        self.assertEqual(get_state(self.alice)["sessionId"], "alice-walk")

    def test_deleting_the_account_removes_the_state(self):
        set_state(self.alice, snapshot())
        self.alice.delete()
        self.assertEqual(TrackingState.objects.count(), 0)

    def test_the_returned_state_is_a_copy(self):
        set_state(self.alice, snapshot(score=10))
        first = get_state(self.alice)
        first["riskScore"] = 99
        self.assertEqual(get_state(self.alice)["riskScore"], 10)


class FreshnessAndRetentionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password=PASSWORD)

    def age(self, **delta):
        TrackingState.objects.filter(user=self.user).update(updated_at=timezone.now() - timedelta(**delta))

    def test_fresh_state_is_not_stale(self):
        set_state(self.user, snapshot())
        state = get_state(self.user)
        self.assertFalse(state["stale"])
        self.assertLess(state["ageSeconds"], 5)

    def test_old_state_is_flagged_stale_but_still_returned(self):
        set_state(self.user, snapshot("old-walk", 33))
        self.age(minutes=10)
        state = get_state(self.user)
        self.assertTrue(state["stale"])
        self.assertGreaterEqual(state["ageSeconds"], 600)
        self.assertEqual(state["sessionId"], "old-walk")

    def test_state_past_retention_is_treated_as_absent(self):
        set_state(self.user, snapshot("ancient"))
        self.age(hours=25)
        self.assertEqual(get_state(self.user)["sessionId"], "idle")

    def test_purge_removes_expired_data_and_keeps_recent_data(self):
        other = User.objects.create_user("bob", password=PASSWORD)
        set_state(self.user, snapshot("expired"))
        self.age(hours=30)
        set_state(other, snapshot("recent"))
        old, new = timezone.now() - timedelta(days=45), timezone.now() - timedelta(days=2)
        for when, owner in ((old, self.user), (new, self.user), (old, None)):
            log = LocationLog.objects.create(user=owner, session_id="s", latitude=1, longitude=2)
            LocationLog.objects.filter(pk=log.pk).update(timestamp=when)
            risk = RiskAnalysis.objects.create(
                user=owner, session_id="s", risk_score=1, safety_score=99, risk_level="Low",
                latitude=1, longitude=2, label="", factors={}, alert_triggered=False,
            )
            RiskAnalysis.objects.filter(pk=risk.pk).update(analyzed_at=when)

        out = io.StringIO()
        call_command("purge_location_data", stdout=out)

        self.assertEqual(list(TrackingState.objects.values_list("user__username", flat=True)), ["bob"])
        self.assertEqual(LocationLog.objects.count(), 1)
        self.assertEqual(RiskAnalysis.objects.count(), 1)
        self.assertIn("deleted 1 tracking snapshots", out.getvalue())

    def test_dry_run_deletes_nothing(self):
        set_state(self.user, snapshot())
        self.age(hours=30)
        out = io.StringIO()
        call_command("purge_location_data", "--dry-run", stdout=out)
        self.assertEqual(TrackingState.objects.count(), 1)
        self.assertIn("would delete 1 tracking snapshots", out.getvalue())


class ConcurrencyTests(TransactionTestCase):
    """Several threads, each with its own database connection, update one user's state."""

    def test_concurrent_updates_keep_a_single_consistent_row(self):
        user = User.objects.create_user("alice", password=PASSWORD)
        workers, errors = 6, []
        barrier = threading.Barrier(workers)

        def work(index):
            try:
                barrier.wait()
                set_state(user, snapshot(score=index, stamp=f"2026-01-01T10:00:{index:02d}+00:00"))
            except Exception as exc:  # noqa: BLE001 - surfaced by the assertion below
                errors.append(exc)
            finally:
                close_old_connections()
                connection.close()

        threads = [threading.Thread(target=work, args=(i,)) for i in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(errors, [])
        rows = TrackingState.objects.filter(user=user)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.get().version, workers)
        # The snapshot with the latest timestamp wins regardless of arrival order.
        self.assertEqual(get_state(user)["riskScore"], workers - 1)


class TrackingApiTests(NoExternalCallsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.alice = User.objects.create_user("alice", password=PASSWORD)
        self.bob = User.objects.create_user("bob", password=PASSWORD)
        self.alice_client = APIClient()
        self.alice_client.force_authenticate(self.alice)
        self.bob_client = APIClient()
        self.bob_client.force_authenticate(self.bob)

    def start(self, client, **payload):
        return client.post(reverse("start-tracking"), payload, format="json")

    def test_responses_keep_the_original_fields_and_add_freshness(self):
        started = self.start(self.alice_client, demoNight=True).data
        expected = {
            "sessionId", "safetyScore", "riskScore", "status", "alertTriggered", "emergencyMessage",
            "alertChannel", "location", "timestamp",
        }
        self.assertTrue(expected <= set(started), expected - set(started))
        self.assertTrue({"updatedAt", "ageSeconds", "stale"} <= set(started))
        self.assertFalse(started["stale"])

    def test_current_risk_returns_what_start_tracking_stored(self):
        started = self.start(self.alice_client, demoNight=True, demoIsolated=True).data
        current = self.alice_client.get(reverse("risk")).data
        for key in ("sessionId", "riskScore", "status", "timestamp"):
            self.assertEqual(current[key], started[key])

    def test_location_update_replaces_the_snapshot(self):
        self.start(self.alice_client)
        self.alice_client.post(reverse("location"), {"demoNight": True, "demoIsolated": True}, format="json")
        self.assertEqual(TrackingState.objects.filter(user=self.alice).count(), 1)
        self.assertEqual(TrackingState.objects.get(user=self.alice).version, 2)

    def test_other_users_never_see_the_snapshot(self):
        self.start(self.alice_client, demoNight=True, demoIsolated=True)
        self.assertEqual(self.bob_client.get(reverse("risk")).data["sessionId"], "idle")
        self.start(self.bob_client)
        self.assertEqual(TrackingState.objects.count(), 2)

    def test_stale_snapshot_is_flagged_through_the_api(self):
        self.start(self.alice_client)
        TrackingState.objects.update(updated_at=timezone.now() - timedelta(minutes=10))
        data = self.alice_client.get(reverse("risk")).data
        self.assertTrue(data["stale"])
        self.assertGreaterEqual(data["ageSeconds"], 600)

    def test_anonymous_requests_are_still_rejected(self):
        self.assertEqual(APIClient().get(reverse("risk")).status_code, 401)
