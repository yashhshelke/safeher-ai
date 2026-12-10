from __future__ import annotations

from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

from safeher_ai.throttling import LoginIPThrottle, LoginUsernameThrottle, RefreshIPThrottle, RegisterIPThrottle

from .models import EmergencyContact
from .serializers import (
    EmergencyContactSerializer,
    LoginSerializer,
    ProfileSerializer,
    RegisterSerializer,
)


# -- Auth ----------------------------------------------------------------------

@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([RegisterIPThrottle])
def register(request):
    """POST /api/register/ - Create a new user account."""
    serializer = RegisterSerializer(data=request.data)
    if serializer.is_valid():
        user = serializer.save()
        refresh = RefreshToken.for_user(user)
        profile_data = ProfileSerializer(user).data
        return Response(
            {
                "message": "Account created successfully.",
                "user": profile_data,
                "tokens": {
                    "access": str(refresh.access_token),
                    "refresh": str(refresh),
                },
            },
            status=status.HTTP_201_CREATED,
        )
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([LoginIPThrottle, LoginUsernameThrottle])
def login(request):
    """POST /api/login/ - Authenticate and receive JWT tokens."""
    serializer = LoginSerializer(data=request.data)
    if serializer.is_valid():
        user = serializer.validated_data["user"]
        refresh = RefreshToken.for_user(user)
        profile_data = ProfileSerializer(user).data
        return Response(
            {
                "message": "Login successful.",
                "user": profile_data,
                "tokens": {
                    "access": str(refresh.access_token),
                    "refresh": str(refresh),
                },
            }
        )
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([RefreshIPThrottle])
def logout(request):
    """POST /api/logout/ - Blacklist the supplied refresh token.

    Possessing the refresh token is the credential, so this works after the access
    token has expired. A signed-in caller may only revoke their own token.
    """
    refresh_token = request.data.get("refresh")
    if not refresh_token:
        return Response({"error": "refresh token is required."}, status=status.HTTP_400_BAD_REQUEST)
    try:
        token = RefreshToken(refresh_token)
    except TokenError:
        return Response({"error": "Invalid or expired refresh token."}, status=status.HTTP_400_BAD_REQUEST)
    owner_id = str(token.payload.get(api_settings.USER_ID_CLAIM, ""))
    if request.user.is_authenticated and owner_id != str(request.user.pk):
        return Response({"error": "Invalid or expired refresh token."}, status=status.HTTP_400_BAD_REQUEST)
    token.blacklist()
    return Response({"message": "Logged out successfully."})


# -- Profile -------------------------------------------------------------------

@api_view(["GET", "PUT", "PATCH"])
@permission_classes([IsAuthenticated])
def profile(request):
    """GET/PUT /api/profile/ - Retrieve or update the authenticated user's profile."""
    if request.method == "GET":
        serializer = ProfileSerializer(request.user)
        return Response(serializer.data)

    serializer = ProfileSerializer(request.user, data=request.data, partial=request.method == "PATCH")
    if serializer.is_valid():
        serializer.save()
        return Response(serializer.data)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


# -- Emergency Contacts --------------------------------------------------------

@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def emergency_contacts(request):
    """GET/POST /api/emergency/contacts/ - List or add emergency contacts."""
    if request.method == "GET":
        contacts = EmergencyContact.objects.filter(user=request.user)
        serializer = EmergencyContactSerializer(contacts, many=True)
        return Response({"contacts": serializer.data, "count": contacts.count()})

    serializer = EmergencyContactSerializer(data=request.data, context={"request": request})
    if serializer.is_valid():
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(["PUT", "DELETE"])
@permission_classes([IsAuthenticated])
def emergency_contact_detail(request, pk):
    """PUT/DELETE /api/emergency/contacts/<pk>/"""
    try:
        contact = EmergencyContact.objects.get(pk=pk, user=request.user)
    except EmergencyContact.DoesNotExist:
        return Response({"error": "Contact not found."}, status=status.HTTP_404_NOT_FOUND)

    if request.method == "DELETE":
        contact.delete()
        return Response({"message": "Contact removed."})

    serializer = EmergencyContactSerializer(contact, data=request.data, partial=True, context={"request": request})
    if serializer.is_valid():
        serializer.save()
        return Response(serializer.data)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ThrottledTokenRefreshView(TokenRefreshView):
    """simplejwt's refresh endpoint with a per-address rate limit."""

    throttle_classes = [RefreshIPThrottle]
