/** Client-side defense-in-depth redaction for hardcoded credentials and API tokens. */

const TOKEN_PATTERNS: RegExp[] = [
  /\bgsk_[A-Za-z0-9_-]{8,}\b/g,
  /\bgh[pousr]_[A-Za-z0-9_]{8,}\b/g,
  /\bgithub_pat_[A-Za-z0-9_]{8,}\b/g,
  /\bAKIA[0-9A-Z]{16}\b/g,
  /\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}\b/g,
  /\bAIza[0-9A-Za-z_-]{20,}\b/g,
  /\bxox[baprs]-[A-Za-z0-9-]{10,}\b/g,
];

const PEM_PATTERN =
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/g;

const URI_CRED_PATTERN =
  /(\b(?:postgres(?:ql)?|redis|rediss|mysql|mongodb(?:\+srv)?|amqp|https?):\/\/[^:/@\s]+:)([^@\s]+)(@)/g;

const BEARER_PATTERN = /(Bearer\s+)[A-Za-z0-9._-]{12,}/gi;

const ASSIGNMENT_PATTERN =
  /(\b[A-Za-z0-9_]*(?:secret_key|secret|password|passwd|pwd|api_key|apikey|access_token|auth_token|private_key|client_secret|aws_secret_access_key|aws_secret_key|signing_key|jwt_secret)[A-Za-z0-9_]*\b\s*[:=]\s*)(["'])([^"'\n]{4,})\2/gi;

const ENV_DEFAULT_PATTERN =
  /((?:os\.environ\.get|os\.getenv)\(\s*["'][A-Za-z0-9_]*(?:SECRET|PASSWORD|TOKEN|KEY)[A-Za-z0-9_]*["']\s*,\s*)(["'])([^"'\n]{4,})\2/gi;

export function redactSecrets(input?: string | null): string {
  if (!input) return input ?? '';
  let out = input
    .replace(PEM_PATTERN, '-----BEGIN PRIVATE KEY-----\n***REDACTED***\n-----END PRIVATE KEY-----')
    .replace(URI_CRED_PATTERN, '$1***REDACTED***$3')
    .replace(BEARER_PATTERN, '$1***REDACTED***');

  for (const pat of TOKEN_PATTERNS) {
    out = out.replace(pat, '***REDACTED***');
  }

  out = out.replace(ASSIGNMENT_PATTERN, '$1$2***REDACTED***$2');
  out = out.replace(ENV_DEFAULT_PATTERN, '$1$2***REDACTED***$2');
  return out;
}
