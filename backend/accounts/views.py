"""Views for Accounts app."""

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .models import APIKey, Organization, User
from .permissions import IsOrgAdmin
from .serializers import (
    APIKeySerializer,
    CustomTokenObtainPairSerializer,
    EmailVerificationSerializer,
    OrganizationSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    PublicRegisterSerializer,
    ResendVerificationSerializer,
    UserRegistrationSerializer,
    UserSerializer,
)
from .services import APIKeyService, AuthEmailService, AuthTokenService, UserService

REFRESH_COOKIE_NAME = "scai_refresh_token"


def _set_refresh_cookie(response: Response, refresh_token: str, remember_me: bool = False) -> None:
    samesite = "None" if not settings.DEBUG else "Lax"
    kwargs = {
        "key": REFRESH_COOKIE_NAME,
        "value": refresh_token,
        "httponly": True,
        "secure": not settings.DEBUG,
        "samesite": samesite,
        "path": "/",
    }
    if remember_me:
        kwargs["max_age"] = 7 * 24 * 60 * 60
    response.set_cookie(**kwargs)


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/")


class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_login"

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        remember_me = getattr(serializer, "_remember_me", False)
        response = Response(data, status=status.HTTP_200_OK)
        if data.get("refresh"):
            _set_refresh_cookie(response, data["refresh"], remember_me=remember_me)
        return response


class CookieTokenRefreshView(TokenRefreshView):
    def post(self, request, *args, **kwargs):
        data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
        if not data.get("refresh") and REFRESH_COOKIE_NAME in request.COOKIES:
            data["refresh"] = request.COOKIES.get(REFRESH_COOKIE_NAME)

        serializer = self.get_serializer(data=data)
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_401_UNAUTHORIZED)

        response = Response(serializer.validated_data, status=status.HTTP_200_OK)
        if serializer.validated_data.get("refresh"):
            _set_refresh_cookie(response, serializer.validated_data["refresh"], remember_me=True)
        return response


class PublicRegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_register"

    def post(self, request):
        serializer = PublicRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user, email_sent = UserService.register_public_user(
            full_name=serializer.validated_data["full_name"],
            email=serializer.validated_data["email"],
            password=serializer.validated_data["password"],
        )

        requires_verification = bool(getattr(settings, "REQUIRE_EMAIL_VERIFICATION", False))
        email_configured = AuthEmailService.is_configured()

        payload = {
            "success": True,
            "message": "Account created successfully",
            "user": {
                "id": str(user.id),
                "email": user.email,
                "full_name": user.full_name,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "role": user.role,
                "email_verified": user.email_verified,
            },
            "requires_verification": requires_verification,
            "verification_email_sent": email_sent,
            "email_configured": email_configured,
        }

        response_status = status.HTTP_201_CREATED
        if not requires_verification:
            tokens = AuthTokenService.issue_jwt_tokens(user)
            payload["access"] = tokens["access"]
            payload["refresh"] = tokens["refresh"]
            response = Response(payload, status=response_status)
            _set_refresh_cookie(response, tokens["refresh"], remember_me=False)
            return response

        return Response(payload, status=response_status)


class LogoutView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        refresh_token = request.data.get("refresh") or request.COOKIES.get(REFRESH_COOKIE_NAME)
        if refresh_token:
            try:
                token = RefreshToken(refresh_token)
                token.blacklist()
            except Exception:
                pass
        response = Response({"success": True, "message": "Signed out successfully."}, status=status.HTTP_200_OK)
        _clear_refresh_cookie(response)
        return response


class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_password_reset"

    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = AuthTokenService.request_password_reset(serializer.validated_data["email"])
        return Response(
            {
                "success": True,
                "message": "If an account exists with that email address, password reset instructions have been sent.",
                "email_configured": result["email_configured"],
            },
            status=status.HTTP_200_OK,
        )


class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_password_reset"

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            AuthTokenService.confirm_password_reset(
                raw_token=serializer.validated_data["token"],
                new_password=serializer.validated_data["new_password"],
            )
        except DjangoValidationError as exc:
            return Response(
                {"success": False, "detail": exc.messages[0] if exc.messages else str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {"success": True, "message": "Password has been reset successfully. You can now sign in."},
            status=status.HTTP_200_OK,
        )


class VerifyEmailView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_verify_resend"

    def post(self, request):
        serializer = EmailVerificationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            user = AuthTokenService.verify_email(serializer.validated_data["token"])
        except DjangoValidationError as exc:
            return Response(
                {"success": False, "detail": exc.messages[0] if exc.messages else str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {
                "success": True,
                "message": "Email address verified successfully.",
                "user": UserSerializer(user).data,
            },
            status=status.HTTP_200_OK,
        )


class ResendVerificationView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_verify_resend"

    def post(self, request):
        serializer = ResendVerificationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = AuthTokenService.resend_verification(serializer.validated_data["email"])
        if result.get("cooldown"):
            return Response(
                {"success": False, "detail": "Please wait 60 seconds before requesting another verification email."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        return Response(
            {
                "success": True,
                "message": "If your account requires verification, a new verification link has been sent.",
                "email_configured": result["email_configured"],
                "email_sent": result["email_sent"],
            },
            status=status.HTTP_200_OK,
        )


class OrganizationViewSet(viewsets.ModelViewSet):
    serializer_class = OrganizationSerializer
    permission_classes = [IsAuthenticated, IsOrgAdmin]

    def get_queryset(self):
        if not self.request.user.organization:
            return Organization.objects.none()
        return Organization.objects.filter(id=self.request.user.organization.id)


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer

    def get_permissions(self):
        if self.action == 'create_enterprise_user':
            return [AllowAny()]
        return [IsAuthenticated(), IsOrgAdmin()]

    def get_queryset(self):
        if not self.request.user.organization:
            return User.objects.none()
        return User.objects.filter(organization=self.request.user.organization)

    @action(detail=False, methods=['post'], permission_classes=[AllowAny])
    def create_enterprise_user(self, request):
        """Public endpoint for initial enterprise registration."""
        serializer = UserRegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class APIKeyViewSet(viewsets.ModelViewSet):
    serializer_class = APIKeySerializer
    permission_classes = [IsAuthenticated, IsOrgAdmin]

    def get_queryset(self):
        if not self.request.user.organization:
            return APIKey.objects.none()
        return APIKey.objects.filter(organization=self.request.user.organization)

    def create(self, request, *args, **kwargs):
        name = request.data.get('name')
        scopes = request.data.get('scopes', ["repo:read", "scan:write"])
        
        if not name:
            return Response({"error": "Name is required"}, status=status.HTTP_400_BAD_REQUEST)
            
        api_key, raw_key = APIKeyService.generate_key(
            org=request.user.organization,
            user=request.user,
            name=name,
            scopes=scopes
        )
        
        data = self.get_serializer(api_key).data
        data['raw_key'] = raw_key  # Only time it will ever be shown
        return Response(data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def revoke(self, request, pk=None):
        api_key = self.get_object()
        api_key.is_revoked = True
        api_key.save()
        return Response({"status": "revoked"})


class CurrentUserView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        serializer = UserSerializer(request.user)
        return Response(serializer.data)
