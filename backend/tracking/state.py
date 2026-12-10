"""Per-user tracking snapshot used by the legacy tracking endpoints.

The snapshot is stored in the database (``TrackingState``, one row per user), so it
is shared by every worker, survives restarts and is isolated by the authenticated
user. Responses keep the original snapshot fields and add three informational ones:

``updatedAt``   when the snapshot was stored (ISO 8601, empty when idle)
``ageSeconds``  seconds since it was stored
``stale``       true when it is older than ``SAFEHER_TRACKING_STALE_SECONDS``, so a
                client can show "last known location" instead of treating it as live

A snapshot older than ``SAFEHER_TRACKING_RETENTION_HOURS`` is treated as absent and is
removed by ``manage.py purge_location_data``.
"""
from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import TrackingState
from .services import DEFAULT_LOCATION, SafeHerSnapshot, snapshot_to_dict


def _idle_state() -> dict:
    state = snapshot_to_dict(
        SafeHerSnapshot(
            sessionId="idle",
            safetyScore=94,
            riskScore=6,
            status="Safe",
            alertTriggered=False,
            emergencyMessage="Tracking is idle. Start monitoring to evaluate the route in real time.",
            alertChannel="Monitoring",
            location=DEFAULT_LOCATION,
            timestamp="",
        )
    )
    return {**state, "updatedAt": "", "ageSeconds": None, "stale": False}


def _with_freshness(row: TrackingState) -> dict:
    age = max(0, int((timezone.now() - row.updated_at).total_seconds()))
    stale_after = getattr(settings, "SAFEHER_TRACKING_STALE_SECONDS", 120)
    return {
        **row.state,
        "updatedAt": row.updated_at.isoformat(),
        "ageSeconds": age,
        "stale": age > stale_after,
    }


def _retention_cutoff():
    hours = getattr(settings, "SAFEHER_TRACKING_RETENTION_HOURS", 24)
    return timezone.now() - timedelta(hours=hours)


def get_state(user) -> dict:
    """Return the user's latest snapshot with freshness fields, or the idle snapshot."""
    row = TrackingState.objects.filter(user=user, updated_at__gte=_retention_cutoff()).first()
    return _with_freshness(row) if row else _idle_state()


def set_state(user, state: dict) -> dict:
    """Store ``state`` for ``user`` and return it with freshness fields.

    The write is an atomic upsert on a unique row per user. If two requests race, the
    snapshot with the later ``timestamp`` wins, so a slow request that computed its
    snapshot earlier cannot overwrite a newer one.
    """
    with transaction.atomic():
        row, created = TrackingState.objects.select_for_update().get_or_create(
            user=user, defaults={"state": dict(state)}
        )
        if not created:
            stored = (row.state or {}).get("timestamp", "")
            incoming = state.get("timestamp", "")
            if not (stored and incoming and incoming < stored):
                row.state = dict(state)
            row.version = F("version") + 1
            row.updated_at = timezone.now()
            row.save(update_fields=["state", "version", "updated_at"])
            row.refresh_from_db()
    return _with_freshness(row)


def clear_state(user) -> None:
    """Delete the user's stored snapshot (used on logout)."""
    TrackingState.objects.filter(user=user).delete()
