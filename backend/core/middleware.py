"""Middleware for SecureCode AI Core Engine."""

import json
import logging
from django.http import RawPostDataException
from django.utils.deprecation import MiddlewareMixin

logger = logging.getLogger(__name__)


class TenantContextMiddleware(MiddlewareMixin):
    """Extracts X-Tenant-ID header and attaches it to the request object."""
    def process_request(self, request):
        tenant_id = request.headers.get('X-Tenant-ID')
        request.tenant_org_id = tenant_id


class AuditLoggingMiddleware(MiddlewareMixin):
    """Captures non-safe method requests and logs them to the audit trail."""
    def process_response(self, request, response):
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            if hasattr(request, 'user') and request.user.is_authenticated:
                from core.services.audit import AuditLoggerService
                try:
                    payload = None
                    try:
                        raw_body = request.body
                    except RawPostDataException:
                        raw_body = None

                    if raw_body:
                        try:
                            payload = json.loads(raw_body)
                        except json.JSONDecodeError:
                            pass

                    # Mask sensitive authentication keys before persisting audit payload
                    if isinstance(payload, dict):
                        for sensitive_key in (
                            'password', 'confirm_password', 'new_password',
                            'old_password', 'token', 'refresh', 'access', 'sso_token',
                        ):
                            if sensitive_key in payload:
                                payload[sensitive_key] = '***'
                    
                    org = request.user.organization
                    ip = request.META.get('REMOTE_ADDR', '0.0.0.0')
                    AuditLoggerService.log_event(
                        org=org,
                        actor=request.user,
                        ip=ip,
                        action=f"{request.method} {request.path}",
                        resource_type="API_ENDPOINT",
                        resource_id=request.path,
                        payload=payload
                    )
                except Exception as e:
                    logger.error(f"Failed to log audit event: {e}")
                    
        return response
