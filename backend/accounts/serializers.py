"""Serializers for Accounts app."""

import re
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import APIKey, Organization, User
from .services import UserService


def _validate_password_complexity(password: str, user=None):
    """Enforce Django password validators plus complexity (upper, lower, digit, special)."""
    try:
        validate_password(password, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(list(exc.messages))

    errors = []
    if len(password) < 8:
        errors.append("Password must be at least 8 characters long.")
    if not re.search(r"[A-Z]", password):
        errors.append("Password must contain at least one uppercase letter.")
    if not re.search(r"[a-z]", password):
        errors.append("Password must contain at least one lowercase letter.")
    if not re.search(r"\d", password):
        errors.append("Password must contain at least one number.")
    if not re.search(r"[!@#$%^&*(),.?\":{}|<>_\-+=\[\]\\/'`~;]", password):
        errors.append("Password must contain at least one special character.")
    if errors:
        raise serializers.ValidationError(errors)


class OrganizationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = '__all__'


class UserSerializer(serializers.ModelSerializer):
    full_name = serializers.ReadOnlyField()
    organization_name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'id',
            'email',
            'first_name',
            'last_name',
            'full_name',
            'organization',
            'organization_name',
            'role',
            'is_active',
            'email_verified',
            'created_at',
        ]
        read_only_fields = ['id', 'organization', 'role', 'is_active', 'email_verified', 'created_at']

    def get_organization_name(self, obj):
        return obj.organization.name if obj.organization else None


class UserRegistrationSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    org_name = serializers.CharField()

    def validate_email(self, value):
        normalized = value.strip().lower()
        if User.objects.filter(email=normalized).exists():
            raise serializers.ValidationError("Email already in use.")
        return normalized

    def create(self, validated_data):
        org_data = {'name': validated_data.pop('org_name')}
        return UserService.provision_enterprise_user(org_data, validated_data)


class PublicRegisterSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, min_length=8, max_length=128)
    confirm_password = serializers.CharField(write_only=True, min_length=8, max_length=128)
    terms_accepted = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs):
        # Explicitly reject privilege-escalation fields if injected by a client
        forbidden_keys = {'role', 'is_staff', 'is_superuser', 'organization', 'email_verified'}
        injected = forbidden_keys.intersection(self.initial_data.keys())
        if injected:
            raise serializers.ValidationError(
                {"detail": f"Unauthorized fields supplied during registration: {', '.join(sorted(injected))}."}
            )

        full_name = attrs.get('full_name', '').strip()
        if len(full_name) < 2:
            raise serializers.ValidationError({"full_name": "Please enter your full name."})
        if '<' in full_name or '>' in full_name:
            raise serializers.ValidationError({"full_name": "Full name contains invalid characters."})
        attrs['full_name'] = full_name

        email = attrs.get('email', '').strip().lower()
        if User.objects.filter(email=email).exists():
            raise serializers.ValidationError({"email": "An account with this email already exists."})
        attrs['email'] = email

        if attrs.get('terms_accepted') is False:
            raise serializers.ValidationError({"terms_accepted": "You must accept the Terms and Conditions."})

        password = attrs.get('password', '')
        confirm_password = attrs.get('confirm_password', '')
        if password != confirm_password:
            raise serializers.ValidationError({"confirm_password": "Passwords do not match."})

        _validate_password_complexity(password)
        return attrs


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)

    def validate_email(self, value):
        return value.strip().lower()


class PasswordResetConfirmSerializer(serializers.Serializer):
    token = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, min_length=8, max_length=128)
    confirm_password = serializers.CharField(write_only=True, min_length=8, max_length=128)

    def validate(self, attrs):
        if attrs['new_password'] != attrs['confirm_password']:
            raise serializers.ValidationError({"confirm_password": "Passwords do not match."})
        _validate_password_complexity(attrs['new_password'])
        return attrs


class EmailVerificationSerializer(serializers.Serializer):
    token = serializers.CharField(write_only=True)


class ResendVerificationSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)

    def validate_email(self, value):
        return value.strip().lower()


class APIKeySerializer(serializers.ModelSerializer):
    class Meta:
        model = APIKey
        fields = ['id', 'name', 'key_prefix', 'scopes', 'expires_at', 'is_revoked', 'created_at']
        read_only_fields = ['id', 'key_prefix', 'is_revoked', 'created_at']


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    remember_me = serializers.BooleanField(required=False, default=False, write_only=True)

    def validate(self, attrs):
        email = attrs.get(self.username_field, '')
        if isinstance(email, str):
            attrs[self.username_field] = email.strip().lower()

        remember_me = bool(attrs.pop('remember_me', False))
        data = super().validate(attrs)

        if not self.user.is_active:
            raise AuthenticationFailed("This account has been disabled.")

        if getattr(settings, "REQUIRE_EMAIL_VERIFICATION", False) and not self.user.email_verified:
            raise PermissionDenied(
                "Email address is not verified. Please check your inbox or request a new verification email."
            )

        self._remember_me = remember_me
        data['user'] = {
            'id': str(self.user.id),
            'email': self.user.email,
            'full_name': self.user.full_name,
            'first_name': self.user.first_name,
            'last_name': self.user.last_name,
            'role': self.user.role,
            'email_verified': self.user.email_verified,
            'organization_id': str(self.user.organization.id) if self.user.organization else None,
        }
        return data
