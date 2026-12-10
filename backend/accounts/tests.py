"""Authentication, authorization and profile/contact API tests."""
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from .models import EmergencyContact, User

PASSWORD = "S3cure-pass-phrase"


def register_payload(**overrides):
    payload = {
        "username": "asha",
        "email": "asha@example.test",
        "password": PASSWORD,
        "password_confirm": PASSWORD,
        "phone": "+910000000001",
        "first_name": "Asha",
        "last_name": "Test",
    }
    payload.update(overrides)
    return payload


def make_user(username="asha", **extra):
    return User.objects.create_user(
        username=username, email=f"{username}@example.test", password=PASSWORD, **extra
    )


class AuthenticatedTestCase(APITestCase):
    def authenticate(self, user):
        response = self.client.post(
            reverse("auth-login"), {"username": user.username, "password": PASSWORD}
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['tokens']['access']}")
        return response.data["tokens"]


class RegisterTests(APITestCase):
    def test_register_returns_user_and_tokens(self):
        response = self.client.post(reverse("auth-register"), register_payload())
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["user"]["username"], "asha")
        self.assertIn("access", response.data["tokens"])
        self.assertIn("refresh", response.data["tokens"])
        self.assertNotIn("password", response.data["user"])
        self.assertTrue(User.objects.get(username="asha").check_password(PASSWORD))

    def test_register_creates_primary_emergency_contact(self):
        payload = register_payload(
            emergency_contact_name="Mira",
            emergency_contact_phone="+910000000002",
            emergency_contact_email="mira@example.test",
            emergency_contact_relationship="friend",
        )
        response = self.client.post(reverse("auth-register"), payload)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        contact = EmergencyContact.objects.get(user__username="asha")
        self.assertTrue(contact.is_primary)
        self.assertEqual(contact.relationship, "friend")

    def test_register_rejects_password_mismatch(self):
        response = self.client.post(
            reverse("auth-register"), register_payload(password_confirm="different-one")
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("password_confirm", response.data)
        self.assertFalse(User.objects.filter(username="asha").exists())

    def test_register_rejects_short_password(self):
        response = self.client.post(
            reverse("auth-register"), register_payload(password="abc", password_confirm="abc")
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_register_rejects_duplicate_username(self):
        make_user("asha")
        response = self.client.post(reverse("auth-register"), register_payload())
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_register_requires_name_and_phone_for_partial_contact(self):
        response = self.client.post(
            reverse("auth-register"), register_payload(emergency_contact_name="Mira")
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(User.objects.filter(username="asha").exists())


class LoginTests(APITestCase):
    def setUp(self):
        make_user("asha")

    def test_login_success(self):
        response = self.client.post(
            reverse("auth-login"), {"username": "asha", "password": PASSWORD}
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["user"]["username"], "asha")
        self.assertIn("access", response.data["tokens"])

    def test_login_wrong_password(self):
        response = self.client.post(
            reverse("auth-login"), {"username": "asha", "password": "wrong-password"}
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertNotIn("tokens", response.data)

    def test_login_unknown_user(self):
        response = self.client.post(
            reverse("auth-login"), {"username": "nobody", "password": PASSWORD}
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_login_inactive_user_is_rejected(self):
        User.objects.filter(username="asha").update(is_active=False)
        response = self.client.post(
            reverse("auth-login"), {"username": "asha", "password": PASSWORD}
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class TokenTests(AuthenticatedTestCase):
    def setUp(self):
        self.user = make_user("asha")

    def test_refresh_token_issues_new_access_token(self):
        tokens = self.authenticate(self.user)
        self.client.credentials()
        response = self.client.post(reverse("token-refresh"), {"refresh": tokens["refresh"]})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("access", response.data)

    def test_logout_blacklists_refresh_token(self):
        tokens = self.authenticate(self.user)
        response = self.client.post(reverse("auth-logout"), {"refresh": tokens["refresh"]})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.client.credentials()
        reuse = self.client.post(reverse("token-refresh"), {"refresh": tokens["refresh"]})
        self.assertEqual(reuse.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_requires_refresh_token(self):
        self.authenticate(self.user)
        response = self.client.post(reverse("auth-logout"), {})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_logout_rejects_an_invalid_refresh_token_without_authentication(self):
        # Logout is public: the refresh token is the credential (see safeher_ai/test_final_review.py).
        response = self.client.post(reverse("auth-logout"), {"refresh": "x"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_invalid_bearer_token_is_rejected(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer not-a-real-token")
        response = self.client.get(reverse("auth-profile"))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class ProfileTests(AuthenticatedTestCase):
    def setUp(self):
        self.user = make_user("asha", first_name="Asha")

    def test_profile_requires_authentication(self):
        response = self.client.get(reverse("auth-profile"))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_get_profile_returns_own_data(self):
        make_user("other")
        self.authenticate(self.user)
        response = self.client.get(reverse("auth-profile"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["username"], "asha")
        self.assertEqual(response.data["first_name"], "Asha")

    def test_patch_updates_allowed_fields(self):
        self.authenticate(self.user)
        response = self.client.patch(reverse("auth-profile"), {"phone": "+910000000009"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, "+910000000009")

    def test_read_only_fields_cannot_be_changed(self):
        self.authenticate(self.user)
        response = self.client.patch(
            reverse("auth-profile"), {"username": "hijack", "is_verified": True}
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "asha")
        self.assertFalse(self.user.is_verified)


class EmergencyContactTests(AuthenticatedTestCase):
    def setUp(self):
        self.user = make_user("asha")
        self.other = make_user("other")
        self.other_contact = EmergencyContact.objects.create(
            user=self.other, name="Not Yours", phone="+910000000100"
        )

    def test_contacts_require_authentication(self):
        for name in ("contacts", "emergency-contacts"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED, name)

    def test_create_and_list_own_contacts_only(self):
        self.authenticate(self.user)
        created = self.client.post(
            reverse("contacts"), {"name": "Mira", "phone": "+910000000002", "is_primary": True}
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        listing = self.client.get(reverse("contacts"))
        self.assertEqual(listing.data["count"], 1)
        self.assertEqual(listing.data["contacts"][0]["name"], "Mira")

    def test_new_primary_contact_replaces_previous_primary(self):
        self.authenticate(self.user)
        for name in ("First", "Second"):
            self.client.post(
                reverse("contacts"), {"name": name, "phone": "+910000000003", "is_primary": True}
            )
        primaries = EmergencyContact.objects.filter(user=self.user, is_primary=True)
        self.assertEqual([c.name for c in primaries], ["Second"])

    def test_create_validates_required_fields(self):
        self.authenticate(self.user)
        response = self.client.post(reverse("contacts"), {"name": "No phone"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_update_and_delete_own_contact(self):
        contact = EmergencyContact.objects.create(user=self.user, name="Mira", phone="+910000000002")
        self.authenticate(self.user)
        url = reverse("contact-detail", args=[contact.pk])
        updated = self.client.put(url, {"name": "Mira K"})
        self.assertEqual(updated.status_code, status.HTTP_200_OK)
        contact.refresh_from_db()
        self.assertEqual(contact.name, "Mira K")
        deleted = self.client.delete(url)
        self.assertEqual(deleted.status_code, status.HTTP_200_OK)
        self.assertFalse(EmergencyContact.objects.filter(pk=contact.pk).exists())

    def test_cannot_read_update_or_delete_another_users_contact(self):
        self.authenticate(self.user)
        url = reverse("contact-detail", args=[self.other_contact.pk])
        self.assertEqual(self.client.put(url, {"name": "Taken"}).status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.client.delete(url).status_code, status.HTTP_404_NOT_FOUND)
        self.other_contact.refresh_from_db()
        self.assertEqual(self.other_contact.name, "Not Yours")
        listing = self.client.get(reverse("contacts"))
        self.assertEqual(listing.data["count"], 0)
