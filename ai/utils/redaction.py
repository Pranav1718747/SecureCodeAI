"""Secret redaction utilities for SecureCodeAI logs, prompts, errors, and UI payloads."""

import re

_TOKEN_PATTERNS = [
    # Groq, GitHub, AWS, OpenAI/Stripe, Google, Slack tokens
    re.compile(r"\bgsk_[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-(?:proj-|live-|test-|or-v1-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
]

_PEM_PATTERN = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)

_URI_CREDENTIAL_PATTERN = re.compile(
    r"(\b(?:postgres(?:ql)?|redis|rediss|mysql|mongodb(?:\+srv)?|amqp|https?)://[^:/@\s]+:)([^@\s]+)(@)"
)

_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9._-]{12,}", re.IGNORECASE)

# Hardcoded secret assignments: SECRET_KEY = "...", password='...', "api_key": "..."
_ASSIGNMENT_PATTERN = re.compile(
    r"""(?P<prefix>\b[A-Za-z0-9_]*(?:secret_key|secret|password|passwd|pwd|api_key|apikey|access_token|auth_token|private_key|client_secret|aws_secret_access_key|aws_secret_key|signing_key|jwt_secret)[A-Za-z0-9_]*\b\s*[:=]\s*)(?P<quote>["'])(?P<val>[^"'\n]{4,})(?P=quote)""",
    re.IGNORECASE,
)

# os.environ.get('SECRET_KEY', 'django-insecure-...') or getenv("SECRET_KEY", "...")
_ENV_DEFAULT_PATTERN = re.compile(
    r"""(?P<prefix>(?:os\.environ\.get|os\.getenv)\(\s*["'][A-Za-z0-9_]*(?:SECRET|PASSWORD|TOKEN|KEY)[A-Za-z0-9_]*["']\s*,\s*)(?P<quote>["'])(?P<val>[^"'\n]{4,})(?P=quote)""",
    re.IGNORECASE,
)


def _mask_value(val: str) -> str:
    if "***REDACTED***" in val:
        return val
    return "***REDACTED***"


def redact_secrets(text: str | None) -> str:
    """Redact credentials, API keys, and hardcoded secrets from text safely."""
    if not text:
        return "" if text is None else text

    redacted = _PEM_PATTERN.sub("-----BEGIN PRIVATE KEY-----\n***REDACTED***\n-----END PRIVATE KEY-----", text)
    redacted = _URI_CREDENTIAL_PATTERN.sub(r"\1***REDACTED***\3", redacted)
    redacted = _BEARER_PATTERN.sub(r"\1***REDACTED***", redacted)

    for pattern in _TOKEN_PATTERNS:
        redacted = pattern.sub("***REDACTED***", redacted)

    redacted = _ASSIGNMENT_PATTERN.sub(
        lambda m: f"{m.group('prefix')}{m.group('quote')}{_mask_value(m.group('val'))}{m.group('quote')}",
        redacted,
    )
    redacted = _ENV_DEFAULT_PATTERN.sub(
        lambda m: f"{m.group('prefix')}{m.group('quote')}{_mask_value(m.group('val'))}{m.group('quote')}",
        redacted,
    )
    return redacted
