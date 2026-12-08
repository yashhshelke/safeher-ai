"""Per-user, in-memory snapshot used by the legacy tracking endpoints.

State is keyed by the authenticated user's primary key so one user's location
and risk snapshot is never returned to another user. It lives in process memory,
so it is not shared between workers and is reset on restart.
"""
from .services import DEFAULT_LOCATION, SafeHerSnapshot, snapshot_to_dict


def _idle_state() -> dict:
    return snapshot_to_dict(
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


_STATES: dict[int, dict] = {}


def get_state(user) -> dict:
    """Return a copy of the user's current snapshot, or the idle snapshot."""
    return dict(_STATES.get(user.pk) or _idle_state())


def set_state(user, state: dict) -> dict:
    _STATES[user.pk] = dict(state)
    return get_state(user)
