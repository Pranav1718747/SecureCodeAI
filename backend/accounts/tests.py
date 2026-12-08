"""Comprehensive security, authentication, and authorization tests for accounts app."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import EmailVerificationToken, Organization, PasswordResetToken
from accounts.services import AuthTokenService
from core.models import Repository, Scan, Vulnerability

User = get_user_model()


def _test_rest_framework_settings():
    rf = deepcopy(settings.REST_FRAMEWORK)
    rf["DEFAULT_THROTTLE_CLASSES"] = []
    rf["DEFAULT_THROTTLE_RATES"] = {
        "anon": "1000/day",
        "user": "10000/day",
        "scan": "1000/minute",
        "auth_login": "1000/minute",
        "auth_register": "1000/hour",
        "auth_password_reset": "1000/hour",
        "auth_verify_resend": "1000/hour",
    }
    return rf


class ThrottleBypassAPITestCase(APITestCase):
    """Base test case resetting cache and bypassing DRF ScopedRateThrottle class-cached rates."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self._throttle_patcher = patch.object(ScopedRateThrottle, "allow_request", return_value=True)
        self._throttle_patcher.start()
        self.addCleanup(self._throttle_patcher.stop)
        self.addCleanup(cache.clear)


@override_settings(REST_FRAMEWORK=_test_rest_framework_settings())
class PublicRegistrationTests(ThrottleBypassAPITestCase):
    """Tests for POST /api/auth/register/ validation, security, and least-privilege defaults."""

    register_url = "/api/auth/register/"

    def test_successful_registration_creates_least_privilege_user_and_isolated_org(self):
        payload = {
            "full_name": "Alex Morgan",
            "email": "Alex.Morgan@Example.com",
            "password": "Str0ng!Password#2026",
            "confirm_password": "Str0ng!Password#2026",
        }
        response = self.client.post(self.register_url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(response.data["success"])
        user_data = response.data["user"]
        self.assertEqual(user_data["email"], "alex.morgan@example.com")
        self.assertEqual(user_data["role"], "USER")
        self.assertEqual(user_data["first_name"], "Alex")
        self.assertEqual(user_data["last_name"], "Morgan")
        self.assertNotIn("password", user_data)
        self.assertNotIn("password", response.data)

        user = User.objects.get(email="alex.morgan@example.com")
        self.assertEqual(user.role, "USER")
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.email_verified)
        self.assertTrue(user.check_password("Str0ng!Password#2026"))
        self.assertNotEqual(user.password, "Str0ng!Password#2026")
        self.assertIsNotNone(user.organization)
        self.assertIn("Alex", user.organization.name)

    def test_duplicate_email_case_insensitive_rejected(self):
        org = Organization.objects.create(name="Existing Org", slug="existing-org")
        User.objects.create_user(
            email="dev@example.com",
            password="Str0ng!Password#2026",
            organization=org,
        )

        response = self.client.post(
            self.register_url,
            {
                "full_name": "Another User",
                "email": "DEV@Example.com",
                "password": "Str0ng!Password#2026",
                "confirm_password": "Str0ng!Password#2026",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_invalid_email_rejected(self):
        response = self.client.post(
            self.register_url,
            {
                "full_name": "Alex Morgan",
                "email": "not-an-email",
                "password": "Str0ng!Password#2026",
                "confirm_password": "Str0ng!Password#2026",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_weak_passwords_rejected(self):
        weak_candidates = [
            "Short1!",           # < 10 chars
            "lowercase123!",     # no uppercase
            "UPPERCASE123!",     # no lowercase
            "NoDigitsHere!@#",   # no digits
            "NoSpecialChar123",  # no special char
        ]
        for candidate in weak_candidates:
            response = self.client.post(
                self.register_url,
                {
                    "full_name": "Alex Morgan",
                    "email": "alex@example.com",
                    "password": candidate,
                    "confirm_password": candidate,
                },
                format="json",
            )
            self.assertEqual(
                response.status_code,
                status.HTTP_400_BAD_REQUEST,
                f"Expected weak password '{candidate}' to fail",
            )

    def test_password_mismatch_rejected(self):
        response = self.client.post(
            self.register_url,
            {
                "full_name": "Alex Morgan",
                "email": "alex@example.com",
                "password": "Str0ng!Password#2026",
                "confirm_password": "Different!Password#2026",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_missing_fields_rejected(self):
        response = self.client.post(self.register_url, {"email": "only@example.com"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_xss_characters_in_full_name_rejected(self):
        response = self.client.post(
            self.register_url,
            {
                "full_name": "<script>alert(1)</script>",
                "email": "xss@example.com",
                "password": "Str0ng!Password#2026",
                "confirm_password": "Str0ng!Password#2026",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_role_escalation_fields_rejected(self):
        for forbidden_payload in [
            {"role": "ORG_ADMIN"},
            {"is_staff": True},
            {"is_superuser": True},
            {"email_verified": True},
            {"organization": "00000000-0000-0000-0000-000000000001"},
        ]:
            payload = {
                "full_name": "Sneaky User",
                "email": "sneaky@example.com",
                "password": "Str0ng!Password#2026",
                "confirm_password": "Str0ng!Password#2026",
                **forbidden_payload,
            }
            response = self.client.post(self.register_url, payload, format="json")
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertFalse(User.objects.filter(email="sneaky@example.com").exists())


@override_settings(REST_FRAMEWORK=_test_rest_framework_settings())
class LoginAndTokenLifecycleTests(ThrottleBypassAPITestCase):
    """Tests for login, email verification gate, remember_me cookie, refresh, and logout blacklist."""

    login_url = "/api/auth/login/"
    refresh_url = "/api/auth/token/refresh/"
    logout_url = "/api/auth/logout/"

    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="SecOps", slug="secops")
        self.user = User.objects.create_user(
            email="analyst@example.com",
            password="Str0ng!Password#2026",
            first_name="Sec",
            last_name="Analyst",
            role="USER",
            organization=self.org,
            email_verified=False,
        )

    def test_login_succeeds_with_case_insensitive_email_and_sets_cookie(self):
        response = self.client.post(
            self.login_url,
            {"email": "ANALYST@Example.com", "password": "Str0ng!Password#2026", "remember_me": True},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        self.assertEqual(response.data["user"]["email"], "analyst@example.com")
        cookie = response.cookies.get("scai_refresh_token")
        self.assertIsNotNone(cookie)
        self.assertTrue(cookie["httponly"])
        self.assertEqual(int(cookie["max-age"]), 7 * 24 * 60 * 60)

    def test_invalid_credentials_rejected(self):
        response = self.client.post(
            self.login_url,
            {"email": "analyst@example.com", "password": "WrongPassword!99"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(REQUIRE_EMAIL_VERIFICATION=True)
    def test_unverified_user_blocked_when_verification_required(self):
        response = self.client.post(
            self.login_url,
            {"email": "analyst@example.com", "password": "Str0ng!Password#2026"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        self.user.email_verified = True
        self.user.save(update_fields=["email_verified"])
        ok_resp = self.client.post(
            self.login_url,
            {"email": "analyst@example.com", "password": "Str0ng!Password#2026"},
            format="json",
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)

    def test_disabled_user_cannot_login(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        response = self.client.post(
            self.login_url,
            {"email": "analyst@example.com", "password": "Str0ng!Password#2026"},
            format="json",
        )
        self.assertIn(response.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN])

    def test_refresh_and_logout_blacklists_token(self):
        login_res = self.client.post(
            self.login_url,
            {"email": "analyst@example.com", "password": "Str0ng!Password#2026"},
            format="json",
        )
        access = login_res.data["access"]
        refresh = login_res.data["refresh"]

        refresh_res = self.client.post(self.refresh_url, {"refresh": refresh}, format="json")
        self.assertEqual(refresh_res.status_code, status.HTTP_200_OK)
        rotated_refresh = refresh_res.data["refresh"]

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        logout_res = self.client.post(self.logout_url, {"refresh": rotated_refresh}, format="json")
        self.assertEqual(logout_res.status_code, status.HTTP_200_OK)

        reuse_res = self.client.post(self.refresh_url, {"refresh": rotated_refresh}, format="json")
        self.assertEqual(reuse_res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_expired_refresh_token_rejected(self):
        token = RefreshToken.for_user(self.user)
        token["exp"] = int((timezone.now() - timedelta(minutes=5)).timestamp())
        res = self.client.post(self.refresh_url, {"refresh": str(token)}, format="json")
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)


@override_settings(REST_FRAMEWORK=_test_rest_framework_settings())
class RBACAndTenantIsolationTests(ThrottleBypassAPITestCase):
    """Tests for RBAC enforcement, org isolation, admin access preservation, and IDOR protection."""

    def setUp(self):
        super().setUp()
        self.org_a = Organization.objects.create(name="Org Alpha", slug="org-alpha")
        self.org_b = Organization.objects.create(name="Org Beta", slug="org-beta")

        self.admin_a = User.objects.create_user(
            email="admin@alpha.com",
            password="Str0ng!Password#2026",
            role="ORG_ADMIN",
            organization=self.org_a,
            email_verified=True,
        )
        self.user_a = User.objects.create_user(
            email="user@alpha.com",
            password="Str0ng!Password#2026",
            role="USER",
            organization=self.org_a,
            email_verified=True,
        )
        self.unverified_admin_a = User.objects.create_user(
            email="unverified-admin@alpha.com",
            password="Str0ng!Password#2026",
            role="ORG_ADMIN",
            organization=self.org_a,
            email_verified=False,
        )
        self.user_b = User.objects.create_user(
            email="user@beta.com",
            password="Str0ng!Password#2026",
            role="USER",
            organization=self.org_b,
            email_verified=True,
        )

        self.repo_a = Repository.objects.create(
            organization=self.org_a,
            name="alpha-app",
            full_name="example/alpha-app",
            clone_url="https://github.com/example/alpha-app",
            language="python",
        )
        self.repo_b = Repository.objects.create(
            organization=self.org_b,
            name="beta-app",
            full_name="example/beta-app",
            clone_url="https://github.com/example/beta-app",
            language="python",
        )
        self.scan_b = Scan.objects.create(repository=self.repo_b, status="COMPLETED")
        self.vuln_b = Vulnerability.objects.create(
            scan=self.scan_b,
            file_path="app.py",
            line_start=10,
            line_end=12,
            snippet="cursor.execute(f'SELECT * FROM users WHERE id={uid}')",
            severity="HIGH",
            cwe_id="CWE-89",
            title="SQL Injection",
            description="Unsanitized query",
        )

    def test_unauthenticated_requests_denied(self):
        self.assertEqual(self.client.get("/api/auth/me/").status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.client.get("/api/v1/repositories/").status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.client.get("/api/v1/accounts/users/").status_code, status.HTTP_401_UNAUTHORIZED)

    def test_standard_user_can_access_dashboard_but_blocked_from_admin_endpoints(self):
        self.client.force_authenticate(user=self.user_a)

        me_res = self.client.get("/api/auth/me/")
        self.assertEqual(me_res.status_code, status.HTTP_200_OK)
        self.assertEqual(me_res.data["role"], "USER")

        repos_res = self.client.get("/api/v1/repositories/")
        self.assertEqual(repos_res.status_code, status.HTTP_200_OK)
        items = repos_res.data.get("results", repos_res.data)
        names = [item["name"] for item in items]
        self.assertEqual(names, ["alpha-app"])

        # Cannot access org-admin user management, API keys, or org settings
        self.assertEqual(
            self.client.get("/api/v1/accounts/users/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.get("/api/v1/accounts/organizations/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.get("/api/v1/accounts/api-keys/").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_cross_tenant_isolation_and_patch_idor_blocked(self):
        self.client.force_authenticate(user=self.user_a)

        res_repo_b = self.client.get(f"/api/v1/repositories/{self.repo_b.id}/")
        self.assertEqual(res_repo_b.status_code, status.HTTP_404_NOT_FOUND)

        res_patch_b = self.client.post(
            "/api/v1/patches/generate/",
            {"vulnerability_id": str(self.vuln_b.id)},
            format="json",
        )
        self.assertEqual(res_patch_b.status_code, status.HTTP_404_NOT_FOUND)

    def test_org_admin_retains_full_admin_access_when_verified(self):
        self.client.force_authenticate(user=self.admin_a)
        self.assertEqual(self.client.get("/api/v1/accounts/users/").status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get("/api/v1/accounts/organizations/").status_code, status.HTTP_200_OK)

    def test_unverified_admin_blocked_from_privileged_endpoints(self):
        self.client.force_authenticate(user=self.unverified_admin_a)
        self.assertEqual(self.client.get("/api/v1/accounts/users/").status_code, status.HTTP_403_FORBIDDEN)


@override_settings(REST_FRAMEWORK=_test_rest_framework_settings())
class PasswordResetAndEmailVerificationTests(ThrottleBypassAPITestCase):
    """Tests for single-use, expiring, hashed password reset & email verification tokens."""

    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="Reset Org", slug="reset-org")
        self.user = User.objects.create_user(
            email="reset@example.com",
            password="Str0ng!Password#2026",
            organization=self.org,
            email_verified=False,
        )

    def test_password_reset_request_is_non_enumerating(self):
        res_known = self.client.post(
            "/api/auth/password-reset/",
            {"email": "reset@example.com"},
            format="json",
        )
        res_unknown = self.client.post(
            "/api/auth/password-reset/",
            {"email": "nonexistent@example.com"},
            format="json",
        )
        self.assertEqual(res_known.status_code, status.HTTP_200_OK)
        self.assertEqual(res_unknown.status_code, status.HTTP_200_OK)
        self.assertEqual(res_known.data["message"], res_unknown.data["message"])

    def test_password_reset_token_is_hashed_single_use_and_expires(self):
        issued_tokens = []

        def _capture_email(user, raw_token):
            issued_tokens.append(raw_token)
            return True

        with patch("accounts.services.AuthEmailService.send_password_reset_email", side_effect=_capture_email):
            req_res = self.client.post(
                "/api/auth/password-reset/",
                {"email": "reset@example.com"},
                format="json",
            )
            self.assertEqual(req_res.status_code, status.HTTP_200_OK)

        raw_token = issued_tokens[0]
        record = PasswordResetToken.objects.get(user=self.user)
        # Raw token must never be stored in plaintext
        self.assertNotEqual(record.token_hash, raw_token)

        # Valid confirmation updates password
        confirm_res = self.client.post(
            "/api/auth/password-reset/confirm/",
            {
                "token": raw_token,
                "new_password": "NewStr0ng!Password#2027",
                "confirm_password": "NewStr0ng!Password#2027",
            },
            format="json",
        )
        self.assertEqual(confirm_res.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewStr0ng!Password#2027"))
        self.assertFalse(self.user.check_password("Str0ng!Password#2026"))

        # Reusing the same token must fail
        reuse_res = self.client.post(
            "/api/auth/password-reset/confirm/",
            {
                "token": raw_token,
                "new_password": "Another!Password#2028",
                "confirm_password": "Another!Password#2028",
            },
            format="json",
        )
        self.assertEqual(reuse_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Expired token must fail
        with patch("accounts.services.AuthEmailService.send_password_reset_email", side_effect=_capture_email):
            self.client.post("/api/auth/password-reset/", {"email": "reset@example.com"}, format="json")
        expired_raw = issued_tokens[1]
        expired_record = PasswordResetToken.objects.filter(
            user=self.user, used_at__isnull=True
        ).latest("created_at")
        expired_record.expires_at = timezone.now() - timedelta(minutes=1)
        expired_record.save(update_fields=["expires_at"])

        expired_res = self.client.post(
            "/api/auth/password-reset/confirm/",
            {
                "token": expired_raw,
                "new_password": "Another!Password#2029",
                "confirm_password": "Another!Password#2029",
            },
            format="json",
        )
        self.assertEqual(expired_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Completely bogus token fails
        bogus_res = self.client.post(
            "/api/auth/password-reset/confirm/",
            {
                "token": "invalid-bogus-token",
                "new_password": "Another!Password#2029",
                "confirm_password": "Another!Password#2029",
            },
            format="json",
        )
        self.assertEqual(bogus_res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_email_verification_token_flow_and_expiry(self):
        raw_token = AuthTokenService.create_email_verification_token(self.user)
        record = EmailVerificationToken.objects.get(user=self.user)
        self.assertNotEqual(record.token_hash, raw_token)

        # Expired token rejected
        record.expires_at = timezone.now() - timedelta(minutes=5)
        record.save(update_fields=["expires_at"])
        expired_res = self.client.post(
            "/api/auth/verify-email/", {"token": raw_token}, format="json"
        )
        self.assertEqual(expired_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Fresh token succeeds
        fresh_token = AuthTokenService.create_email_verification_token(self.user)
        ok_res = self.client.post(
            "/api/auth/verify-email/", {"token": fresh_token}, format="json"
        )
        self.assertEqual(ok_res.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_verified)

        # Reusing verified token rejected
        reuse_res = self.client.post(
            "/api/auth/verify-email/", {"token": fresh_token}, format="json"
        )
        self.assertEqual(reuse_res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_resend_verification_enforces_cooldown_and_non_enumeration(self):
        unverified_org = Organization.objects.create(name="Cooldown Org", slug="cooldown-org")
        User.objects.create_user(
            email="cooldown@example.com",
            password="Str0ng!Password#2026",
            organization=unverified_org,
            email_verified=False,
        )
        with patch("accounts.services.AuthEmailService.send_verification_email", return_value=True):
            first = self.client.post(
                "/api/auth/resend-verification/",
                {"email": "cooldown@example.com"},
                format="json",
            )
            self.assertEqual(first.status_code, status.HTTP_200_OK)

            second = self.client.post(
                "/api/auth/resend-verification/",
                {"email": "cooldown@example.com"},
                format="json",
            )
            self.assertEqual(second.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

            unknown = self.client.post(
                "/api/auth/resend-verification/",
                {"email": "nobody@example.com"},
                format="json",
            )
            self.assertEqual(unknown.status_code, status.HTTP_200_OK)
