"""Services for Accounts app encapsulating core business logic."""

import hashlib
import logging
import secrets
import uuid
from datetime import timedelta

import django.dispatch
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify
from rest_framework_simplejwt.tokens import RefreshToken

from core.exceptions import InvalidAPIKeyException
from .models import (
    APIKey,
    EmailVerificationToken,
    Organization,
    PasswordResetToken,
    User,
)

logger = logging.getLogger(__name__)
user_registered_signal = django.dispatch.Signal()

EMAIL_VERIFICATION_TTL_HOURS = 24
PASSWORD_RESET_TTL_HOURS = 1
RESEND_COOLDOWN_SECONDS = 60


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class AuthEmailService:
    """Sends verification and password reset emails without logging raw tokens."""

    @staticmethod
    def is_configured() -> bool:
        return bool(getattr(settings, "EMAIL_CONFIGURED", False))

    @staticmethod
    def send_verification_email(user: User, raw_token: str) -> bool:
        if not AuthEmailService.is_configured():
            logger.info("Email provider not configured; skipping verification email delivery.")
            return False

        verify_url = f"{settings.FRONTEND_URL}/verify-email?token={raw_token}"
        subject = "Verify your SecureCode AI account"
        message = (
            f"Hello {user.first_name},\n\n"
            "Welcome to SecureCode AI. Please verify your email address by opening the link below:\n\n"
            f"{verify_url}\n\n"
            f"This link expires in {EMAIL_VERIFICATION_TTL_HOURS} hours and can only be used once.\n\n"
            "If you did not create this account, you can safely ignore this email."
        )
        try:
            send_mail(
                subject=subject,
                message=message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
                fail_silently=False,
            )
            return True
        except Exception as exc:
            logger.error(f"Failed to send verification email to user {user.id}: {type(exc).__name__}")
            return False

    @staticmethod
    def send_password_reset_email(user: User, raw_token: str) -> bool:
        if not AuthEmailService.is_configured():
            logger.info("Email provider not configured; skipping password reset email delivery.")
            return False

        reset_url = f"{settings.FRONTEND_URL}/reset-password?token={raw_token}"
        subject = "Reset your SecureCode AI password"
        message = (
            f"Hello {user.first_name},\n\n"
            "We received a request to reset your SecureCode AI password. Open the link below to set a new password:\n\n"
            f"{reset_url}\n\n"
            f"This link expires in {PASSWORD_RESET_TTL_HOURS} hour and can only be used once.\n\n"
            "If you did not request a password reset, no action is required."
        )
        try:
            send_mail(
                subject=subject,
                message=message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
                fail_silently=False,
            )
            return True
        except Exception as exc:
            logger.error(f"Failed to send password reset email to user {user.id}: {type(exc).__name__}")
            return False


class AuthTokenService:
    """Issues and validates single-use, expiring verification & password reset tokens and JWTs."""

    @staticmethod
    def issue_jwt_tokens(user: User) -> dict:
        refresh = RefreshToken.for_user(user)
        return {
            "refresh": str(refresh),
            "access": str(refresh.access_token),
        }

    @staticmethod
    def create_email_verification_token(user: User) -> str:
        # Invalidate prior unused verification tokens for this user
        EmailVerificationToken.objects.filter(user=user, used_at__isnull=True).update(used_at=timezone.now())
        raw_token = secrets.token_urlsafe(32)
        EmailVerificationToken.objects.create(
            user=user,
            token_hash=_hash_token(raw_token),
            expires_at=timezone.now() + timedelta(hours=EMAIL_VERIFICATION_TTL_HOURS),
        )
        return raw_token

    @staticmethod
    @transaction.atomic
    def verify_email(raw_token: str) -> User:
        token_hash = _hash_token(raw_token)
        token_obj = EmailVerificationToken.objects.select_for_update().select_related("user").filter(
            token_hash=token_hash
        ).first()
        if not token_obj or not token_obj.is_valid():
            raise DjangoValidationError("Verification token is invalid or has expired.")

        user = token_obj.user
        user.email_verified = True
        user.save(update_fields=["email_verified", "updated_at"])
        token_obj.used_at = timezone.now()
        token_obj.save(update_fields=["used_at", "updated_at"])
        return user

    @staticmethod
    def resend_verification(email: str) -> dict:
        normalized_email = (email or "").strip().lower()
        user = User.objects.filter(email=normalized_email, is_active=True).first()
        if not user or user.email_verified:
            return {"email_sent": False, "email_configured": AuthEmailService.is_configured(), "cooldown": False}

        latest = EmailVerificationToken.objects.filter(user=user).order_by("-created_at").first()
        if latest and (timezone.now() - latest.created_at).total_seconds() < RESEND_COOLDOWN_SECONDS:
            return {"email_sent": False, "email_configured": AuthEmailService.is_configured(), "cooldown": True}

        raw_token = AuthTokenService.create_email_verification_token(user)
        sent = AuthEmailService.send_verification_email(user, raw_token)
        return {"email_sent": sent, "email_configured": AuthEmailService.is_configured(), "cooldown": False}

    @staticmethod
    @transaction.atomic
    def request_password_reset(email: str) -> dict:
        normalized_email = (email or "").strip().lower()
        user = User.objects.filter(email=normalized_email, is_active=True).first()
        if not user:
            return {"email_sent": False, "email_configured": AuthEmailService.is_configured()}

        PasswordResetToken.objects.filter(user=user, used_at__isnull=True).update(used_at=timezone.now())
        raw_token = secrets.token_urlsafe(32)
        PasswordResetToken.objects.create(
            user=user,
            token_hash=_hash_token(raw_token),
            expires_at=timezone.now() + timedelta(hours=PASSWORD_RESET_TTL_HOURS),
        )
        sent = AuthEmailService.send_password_reset_email(user, raw_token)
        return {"email_sent": sent, "email_configured": AuthEmailService.is_configured()}

    @staticmethod
    @transaction.atomic
    def confirm_password_reset(raw_token: str, new_password: str) -> User:
        token_hash = _hash_token(raw_token)
        token_obj = PasswordResetToken.objects.select_for_update().select_related("user").filter(
            token_hash=token_hash
        ).first()
        if not token_obj or not token_obj.is_valid():
            raise DjangoValidationError("Password reset token is invalid, expired, or has already been used.")

        user = token_obj.user
        validate_password(new_password, user=user)
        user.set_password(new_password)
        user.save(update_fields=["password", "updated_at"])

        token_obj.used_at = timezone.now()
        token_obj.save(update_fields=["used_at", "updated_at"])
        # Invalidate any other unused reset tokens for safety
        PasswordResetToken.objects.filter(user=user, used_at__isnull=True).exclude(id=token_obj.id).update(
            used_at=timezone.now()
        )
        return user


class UserService:
    @staticmethod
    @transaction.atomic
    def provision_enterprise_user(org_data: dict, user_data: dict) -> User:
        """Provision a new enterprise user and organization if it doesn't exist."""
        slug = slugify(org_data['name'])
        domain = slug + ".enterprise.corp"  # fallback domain logic
        
        org, _ = Organization.objects.get_or_create(
            slug=slug,
            defaults={'name': org_data['name'], 'domain': domain}
        )
        
        user = User.objects.create_user(organization=org, **user_data)
        user_registered_signal.send(sender=User, user=user)
        return user

    @staticmethod
    @transaction.atomic
    def register_public_user(full_name: str, email: str, password: str) -> tuple[User, bool]:
        """Register a standard least-privileged user with an isolated personal workspace."""
        parts = [p for p in full_name.strip().split() if p]
        first_name = parts[0][:150] if parts else "User"
        last_name = " ".join(parts[1:])[:150] if len(parts) > 1 else "-"

        unique_suffix = uuid.uuid4().hex[:10]
        org_slug = f"ws-{unique_suffix}"
        org = Organization.objects.create(
            name=f"{first_name}'s Security Workspace"[:255],
            slug=org_slug,
            domain=f"{org_slug}.workspace.local",
            subscription_plan="ENTERPRISE_TRIAL",
        )

        # Explicitly enforce least privilege — never trust client role/flags
        user = User.objects.create_user(
            email=email.strip().lower(),
            password=password,
            first_name=first_name,
            last_name=last_name,
            organization=org,
            role="USER",
            is_staff=False,
            is_superuser=False,
            email_verified=False,
        )

        raw_token = AuthTokenService.create_email_verification_token(user)
        email_sent = AuthEmailService.send_verification_email(user, raw_token)
        user_registered_signal.send(sender=User, user=user)
        return user, email_sent


class APIKeyService:
    @staticmethod
    def generate_key(org: Organization, user: User, name: str, scopes: list = None) -> tuple[APIKey, str]:
        """Generate a new API key, store its hash, and return the plaintext once."""
        if scopes is None:
            scopes = ["repo:read", "scan:write"]
            
        raw_key = secrets.token_urlsafe(32)
        key_prefix = raw_key[:8]
        hashed_key = hashlib.sha256(raw_key.encode('utf-8')).hexdigest()
        
        api_key = APIKey.objects.create(
            organization=org,
            created_by=user,
            name=name,
            key_prefix=key_prefix,
            hashed_key=hashed_key,
            scopes=scopes
        )
        return api_key, raw_key

    @staticmethod
    def validate_key(raw_key: str) -> APIKey:
        """Validate a plaintext API key and return its object if valid."""
        hashed_key = hashlib.sha256(raw_key.encode('utf-8')).hexdigest()
        try:
            key_obj = APIKey.objects.get(hashed_key=hashed_key, is_revoked=False)
            return key_obj
        except APIKey.DoesNotExist:
            raise InvalidAPIKeyException()
