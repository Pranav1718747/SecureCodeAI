"""Database ORM models for Identity, Auth, and Multi-Tenancy."""

from django.db import models
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.utils import timezone
from core.base_models import TimeStampedModel


class Organization(TimeStampedModel):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    domain = models.CharField(max_length=255, unique=True, null=True, blank=True)
    subscription_plan = models.CharField(
        max_length=50, 
        default="ENTERPRISE_TRIAL",
        choices=[
            ("ENTERPRISE_TRIAL", "Enterprise Trial"),
            ("ENTERPRISE_PRO", "Enterprise Pro"),
            ("ENTERPRISE_CUSTOM", "Enterprise Custom"),
        ]
    )
    max_repositories = models.IntegerField(default=50)
    is_active = models.BooleanField(default=True)
    sso_enabled = models.BooleanField(default=False)
    sso_saml_config = models.JSONField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.domain:
            self.domain = f"{self.slug or 'org'}-{str(self.id)[:8]}.example.com"
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("The Email field must be set")
        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('role', 'ORG_ADMIN')
        extra_fields.setdefault('email_verified', True)
        
        if extra_fields.get('is_staff') is not True:
            raise ValueError('Superuser must have is_staff=True.')
        if extra_fields.get('is_superuser') is not True:
            raise ValueError('Superuser must have is_superuser=True.')

        return self.create_user(email, password, **extra_fields)


class User(AbstractUser, TimeStampedModel):
    ROLE_CHOICES = [
        ("USER", "Standard User"),
        ("DEVELOPER", "Developer"),
        ("SECURITY_ANALYST", "Security Analyst"),
        ("SECURITY_LEAD", "Security Lead"),
        ("AUDITOR", "Auditor"),
        ("ORG_ADMIN", "Organization Admin"),
        ("ADMIN", "Platform Administrator"),
    ]

    username = None  # Remove username field
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150)
    email = models.EmailField(unique=True, max_length=254)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, null=True, blank=True)
    role = models.CharField(
        max_length=50, 
        default="DEVELOPER",
        choices=ROLE_CHOICES,
    )
    email_verified = models.BooleanField(default=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name"]

    objects = UserManager()

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def __str__(self):
        return self.email


class EmailVerificationToken(TimeStampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="verification_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    def is_valid(self) -> bool:
        return self.used_at is None and self.expires_at > timezone.now()


class PasswordResetToken(TimeStampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="password_reset_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    def is_valid(self) -> bool:
        return self.used_at is None and self.expires_at > timezone.now()


class APIKey(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    created_by = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    key_prefix = models.CharField(max_length=16)
    hashed_key = models.CharField(max_length=128, unique=True)
    scopes = models.JSONField(default=list)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_revoked = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.name} ({self.key_prefix}...)"
