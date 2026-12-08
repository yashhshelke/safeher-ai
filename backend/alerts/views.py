from __future__ import annotations

from datetime import datetime, timezone

from rest_framework.decorators import api_view, throttle_classes
from rest_framework.response import Response
from rest_framework import status as http_status

from .models import EmergencyAlert
from .services import dispatch_sos, process_voice


def _parse_coordinates(payload) -> tuple[float, float]:
    """Return validated (latitude, longitude). Raises ValueError for bad input."""
    try:
        lat = float(payload.get("latitude", 0.0))
        lng = float(payload.get("longitude", 0.0))
    except (TypeError, ValueError):
        raise ValueError("latitude and longitude must be numbers.")
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise ValueError("latitude or longitude is out of range.")
    return lat, lng


def _parse_risk_score(payload, default: int) -> int:
    try:
        score = int(payload.get("riskScore", default))
    except (TypeError, ValueError):
        raise ValueError("riskScore must be an integer.")
    if not 0 <= score <= 100:
        raise ValueError("riskScore must be between 0 and 100.")
    return score


from safeher_ai.throttling import ExpensiveUserThrottle, SosUserThrottle

@api_view(["POST"])
@throttle_classes([SosUserThrottle])
def sos_activate(request):
    """POST /api/sos/activate/ - Trigger an SOS alert."""
    try:
        payload = request.data or {}
        try:
            lat, lng = _parse_coordinates(payload)
            risk_score = _parse_risk_score(payload, default=95)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=http_status.HTTP_400_BAD_REQUEST)
        session_id = str(payload.get("sessionId", "anonymous"))
        message = str(payload.get("message", ""))

        result = dispatch_sos(
            user=request.user,
            session_id=session_id,
            latitude=lat,
            longitude=lng,
            risk_score=risk_score,
            message=message,
        )
        # A repeat inside the de-duplication window returns the active alert with 200.
        created = not result.get("deduplicated")
        return Response(result, status=http_status.HTTP_201_CREATED if created else http_status.HTTP_200_OK)
    except Exception as exc:
        import logging
        logger = logging.getLogger(__name__)
        logger.exception("SOS activation failed unexpectedly")
        return Response(
            {"error": "SOS activation failed. Please try again or call emergency services."},
            status=http_status.HTTP_500_INTERNAL_SERVER_ERROR
        )



@api_view(["POST"])
def alert_send(request):
    """POST /api/alerts/send/ - Send a custom alert to emergency contacts."""
    payload = request.data or {}
    try:
        lat, lng = _parse_coordinates(payload)
        risk_score = _parse_risk_score(payload, default=0)
    except ValueError as exc:
        return Response({"error": str(exc)}, status=http_status.HTTP_400_BAD_REQUEST)
    session_id = str(payload.get("sessionId", "anonymous"))
    alert_type = str(payload.get("alertType", "MANUAL"))
    message = str(payload.get("message", "Safety alert from SafeHer AI."))

    alert = EmergencyAlert.objects.create(
        user=request.user,
        session_id=session_id,
        alert_type=alert_type,
        status="ACTIVE",
        latitude=lat,
        longitude=lng,
        message=message,
        risk_score=risk_score,
    )

    return Response(
        {
            "alert_id": alert.id,
            "alert_type": alert_type,
            "status": "ACTIVE",
            "message": message,
            "created_at": alert.created_at.isoformat(),
        },
        status=http_status.HTTP_201_CREATED,
    )


@api_view(["GET"])
def alert_list(request):
    """GET /api/alerts/ - List recent emergency alerts."""
    limit = int(request.query_params.get("limit", 50))
    qs = EmergencyAlert.objects.all()
    qs = qs.filter(user=request.user)

    records = list(
        qs[:limit].values(
            "id", "session_id", "alert_type", "status",
            "latitude", "longitude", "message", "risk_score", "created_at"
        )
    )
    return Response({"alerts": records, "count": len(records)})


@api_view(["POST"])
@throttle_classes([ExpensiveUserThrottle])
def voice_detect(request):
    """
    POST /api/voice/detect/
    Detect emergency keywords in voice-transcribed text.
    If triggered, the SOS workflow is automatically initiated.
    """
    payload = request.data or {}
    raw_text = str(payload.get("text", ""))
    session_id = str(payload.get("sessionId", "anonymous"))

    if not raw_text:
        return Response(
            {"error": "Field 'text' is required (transcribed voice content)."},
            status=http_status.HTTP_400_BAD_REQUEST,
        )

    has_location = bool(payload.get("latitude"))
    if has_location:
        try:
            lat, lng = _parse_coordinates(payload)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=http_status.HTTP_400_BAD_REQUEST)
    result = process_voice(user=request.user, raw_text=raw_text, session_id=session_id)

    # Auto-trigger SOS if keyword detected and location is provided
    if result["triggered"] and has_location:
        sos_result = dispatch_sos(
            user=request.user,
            session_id=session_id,
            latitude=lat,
            longitude=lng,
            risk_score=95,
            message=f"Voice emergency keyword '{result['keyword']}' detected.",
        )
        result["sos_dispatched"] = True
        result["sos_alert_id"] = sos_result.get("alert_id")
        result["sos_deduplicated"] = bool(sos_result.get("deduplicated"))
    else:
        result["sos_dispatched"] = False

    return Response(result)
