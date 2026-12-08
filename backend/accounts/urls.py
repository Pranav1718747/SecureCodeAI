"""URLs for Accounts app (shared by /api/v1/accounts/ and /api/auth/)."""

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    APIKeyViewSet,
    CookieTokenRefreshView,
    CurrentUserView,
    CustomTokenObtainPairView,
    LogoutView,
    OrganizationViewSet,
    PasswordResetConfirmView,
    PasswordResetRequestView,
    PublicRegisterView,
    ResendVerificationView,
    UserViewSet,
    VerifyEmailView,
)

router = DefaultRouter()
router.register(r'organizations', OrganizationViewSet, basename='organization')
router.register(r'users', UserViewSet, basename='user')
router.register(r'api-keys', APIKeyViewSet, basename='apikey')

auth_urlpatterns = [
    path('register/', PublicRegisterView.as_view(), name='auth_register'),
    path('login/', CustomTokenObtainPairView.as_view(), name='auth_login'),
    path('logout/', LogoutView.as_view(), name='auth_logout'),
    path('token/', CustomTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('token/refresh/', CookieTokenRefreshView.as_view(), name='token_refresh'),
    path('password-reset/', PasswordResetRequestView.as_view(), name='password_reset_request'),
    path('password-reset/confirm/', PasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('verify-email/', VerifyEmailView.as_view(), name='verify_email'),
    path('resend-verification/', ResendVerificationView.as_view(), name='resend_verification'),
    path('me/', CurrentUserView.as_view(), name='current_user'),
]

urlpatterns = [
    path('', include(router.urls)),
    *auth_urlpatterns,
]
