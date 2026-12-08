"""Deterministic Static & Secret Security Engine (Regex + Python AST, 512MB-safe)."""

import ast
import os
import re
from typing import Any
from ai.security.schemas import Finding, SeverityLevel, OWASPCategory
from ai.utils.redaction import redact_secrets

# Calls/patterns indicating environment-variable lookup or secret manager reference (NOT hardcoded literals)
_ENV_LOOKUP_CALL_RE = re.compile(
    r"""(?:os\.getenv|os\.environ\.get|os\.environ\.get\b|os\.environ\[|environ\.get|config\(|env\(|getenv\(|System\.getenv|process\.env|vault\.|secretsmanager)""",
    re.IGNORECASE,
)

# Check whether an env lookup has an unsafe hardcoded fallback string (e.g., os.getenv("SECRET_KEY", "insecure-fallback"))
_ENV_FALLBACK_LITERAL_RE = re.compile(
    r"""(?:os\.environ\.get|os\.getenv|environ\.get)\(\s*["'][A-Z0-9_]{3,}["']\s*,\s*["']([^"'\n]{8,})["']\s*\)""",
    re.IGNORECASE,
)

# Direct hardcoded literal assignment: password = "...", SECRET_KEY = '...', api_key: "..."
_LITERAL_SECRET_RE = re.compile(
    r"""\b(?P<name>[A-Za-z0-9_]*(?:password|passwd|pwd|secret_key|secret|api_key|apikey|access_token|auth_token|private_key|client_secret|aws_secret_access_key|aws_secret_key|signing_key|jwt_secret)[A-Za-z0-9_]*)\b\s*[:=]\s*(?P<quote>["'])(?P<val>[^"'\n]{6,})(?P=quote)""",
    re.IGNORECASE,
)

# Known high-confidence API/token prefixes anywhere in literal strings
_KNOWN_TOKEN_LITERAL_RE = re.compile(
    r"""["']((?:gsk_[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|AKIA[0-9A-Z]{16}|sk-(?:proj-|live-|test-|or-v1-)?[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}))["']"""
)

# Benign placeholder / masked / env-key-name values that should not trigger false positives
_PLACEHOLDER_VALUES = {
    "***redacted***",
    "changeme",
    "your-api-key",
    "your_api_key",
    "your-secret-key",
    "replace_me",
    "placeholder",
    "example",
    "********",
    "••••••••",
}

SECURITY_RULES: list[dict[str, Any]] = [
    {
        "id": "CWE-89",
        "name": "SQL Injection",
        "owasp": OWASPCategory.A03_INJECTION,
        "severity": SeverityLevel.CRITICAL,
        "pattern": r"(execute|cursor\.execute|raw)\s*\(\s*f[\"'].*(SELECT|INSERT|UPDATE|DELETE)",
        "description": "Raw string formatting in SQL query execution leads to SQL Injection.",
        "explanation": "Constructing SQL queries via string interpolation allows unescaped user input to alter SQL execution logic. Use parameterized queries instead.",
    },
    {
        "id": "CWE-79",
        "name": "Cross-Site Scripting (XSS)",
        "owasp": OWASPCategory.A03_INJECTION,
        "severity": SeverityLevel.HIGH,
        "pattern": r"(dangerouslySetInnerHTML|mark_safe|innerHTML\s*=)",
        "description": "Unsanitized HTML rendering allows arbitrary JavaScript execution.",
        "explanation": "Rendering untrusted input directly to the DOM enables Cross-Site Scripting (XSS). Sanitize or escape untrusted HTML.",
    },
    {
        "id": "CWE-95",
        "name": "Eval / Code Injection",
        "owasp": OWASPCategory.A03_INJECTION,
        "severity": SeverityLevel.CRITICAL,
        "pattern": r"\b(eval|exec)\s*\(",
        "description": "Dynamic execution of arbitrary code via eval/exec.",
        "explanation": "Passing untrusted input to eval/exec allows arbitrary code execution. Replace with ast.literal_eval or safe dispatch.",
    },
    {
        "id": "CWE-78",
        "name": "OS Command Injection",
        "owasp": OWASPCategory.A03_INJECTION,
        "severity": SeverityLevel.HIGH,
        "pattern": r"subprocess\.(?:run|Popen|call|check_output|check_call)\([^)]*shell\s*=\s*True",
        "description": "Subprocess invoked with shell=True increases command injection risk.",
        "explanation": "Avoid shell=True and pass argument lists directly to subprocess.",
    },
    {
        "id": "CWE-502",
        "name": "Insecure Deserialization",
        "owasp": OWASPCategory.A08_INTEGRITY_FAILURES,
        "severity": SeverityLevel.HIGH,
        "pattern": r"\b(pickle\.loads|yaml\.load\s*\(|marshal\.loads)\b",
        "description": "Unsafe deserialization can execute arbitrary objects on untrusted data.",
        "explanation": "Use json.loads or yaml.safe_load instead of pickle/unsafe yaml.load.",
    },
]


def _is_env_reference_line(line: str) -> bool:
    """Return True when the line is reading an environment/secret store variable without a hardcoded literal secret."""
    if not _ENV_LOOKUP_CALL_RE.search(line):
        return False
    # If an env lookup provides a hardcoded non-trivial default secret (e.g. 'django-insecure-...'), flag it
    fallback_match = _ENV_FALLBACK_LITERAL_RE.search(line)
    if fallback_match:
        fallback_val = fallback_match.group(1).strip()
        if fallback_val.lower() not in _PLACEHOLDER_VALUES and not fallback_val.startswith("$"):
            return False
    return True


def _is_placeholder_secret(val: str, var_name: str = "") -> bool:
    lowered = val.strip().lower()
    if lowered in _PLACEHOLDER_VALUES:
        return True
    # Ignore env-var name strings like os.getenv("OPENROUTER_API_KEY") or dict key names matching the var
    if var_name and lowered == var_name.strip().lower():
        return True
    if val.isupper() and "_" in val and " " not in val:
        return True
    if lowered.startswith(("http://", "https://", "postgres://", "redis://")) and "@" not in lowered:
        return True
    return False


def _scan_python_ast(file_path: str, content: str) -> list[Finding]:
    """Fast in-process AST analysis catching dangerous calls without executing code."""
    findings: list[Finding] = []
    try:
        tree = ast.parse(content, filename=file_path)
    except SyntaxError:
        return findings

    lines = content.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func_name = ""
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                owner = getattr(node.func.value, "id", "")
                func_name = f"{owner}.{node.func.attr}" if owner else node.func.attr

            lineno = getattr(node, "lineno", 1)
            snippet = lines[lineno - 1].strip() if 0 < lineno <= len(lines) else func_name

            if func_name in ("eval", "exec"):
                findings.append(
                    Finding(
                        file_path=file_path,
                        line_number=lineno,
                        vulnerability_type="Eval / Code Injection",
                        owasp_category=OWASPCategory.A03_INJECTION,
                        cwe_id="CWE-95",
                        severity=SeverityLevel.CRITICAL,
                        confidence=0.92,
                        description=f"Dynamic code execution via {func_name}() detected by AST parser.",
                        explanation="Replace eval/exec with ast.literal_eval or explicit safe parsing.",
                        code_snippet=redact_secrets(snippet),
                    )
                )
            elif func_name == "pickle.loads" or func_name == "pickle.load":
                findings.append(
                    Finding(
                        file_path=file_path,
                        line_number=lineno,
                        vulnerability_type="Insecure Deserialization",
                        owasp_category=OWASPCategory.A08_INTEGRITY_FAILURES,
                        cwe_id="CWE-502",
                        severity=SeverityLevel.HIGH,
                        confidence=0.90,
                        description="Unsafe pickle deserialization detected by AST parser.",
                        explanation="Avoid deserializing untrusted streams with pickle; use JSON.",
                        code_snippet=redact_secrets(snippet),
                    )
                )
            elif func_name.startswith("subprocess."):
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        findings.append(
                            Finding(
                                file_path=file_path,
                                line_number=lineno,
                                vulnerability_type="OS Command Injection",
                                owasp_category=OWASPCategory.A03_INJECTION,
                                cwe_id="CWE-78",
                                severity=SeverityLevel.HIGH,
                                confidence=0.88,
                                description="Subprocess executed with shell=True detected by AST parser.",
                                explanation="Pass explicit argument lists with shell=False.",
                                code_snippet=redact_secrets(snippet),
                            )
                        )
            elif func_name == "yaml.load":
                has_safe_loader = any(kw.arg == "Loader" for kw in node.keywords)
                if not has_safe_loader:
                    findings.append(
                        Finding(
                            file_path=file_path,
                            line_number=lineno,
                            vulnerability_type="Insecure Deserialization",
                            owasp_category=OWASPCategory.A08_INTEGRITY_FAILURES,
                            cwe_id="CWE-502",
                            severity=SeverityLevel.HIGH,
                            confidence=0.85,
                            description="yaml.load() called without SafeLoader.",
                            explanation="Use yaml.safe_load() or pass Loader=yaml.SafeLoader.",
                            code_snippet=redact_secrets(snippet),
                        )
                    )
    return findings


def scan_file_heuristics(file_path: str, content: str) -> list[Finding]:
    """Run deterministic secret, pattern, and AST static scan on a single file (deduplicated)."""
    raw_findings: list[Finding] = []
    lines = content.splitlines()

    if file_path.lower().endswith(".py"):
        raw_findings.extend(_scan_python_ast(file_path, content))

    for line_idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("//"):
            continue

        # 1. f-string SQL query assignment
        f_match = re.search(
            r"([a-zA-Z0-9_]+)\s*=\s*f[\"'].*(SELECT|INSERT|UPDATE|DELETE)",
            line,
            re.IGNORECASE,
        )
        if f_match:
            raw_findings.append(
                Finding(
                    file_path=file_path,
                    line_number=line_idx,
                    vulnerability_type="SQL Injection",
                    owasp_category=OWASPCategory.A03_INJECTION,
                    cwe_id="CWE-89",
                    severity=SeverityLevel.CRITICAL,
                    confidence=0.90,
                    description="Raw string formatting in SQL query string.",
                    explanation="Constructing SQL queries via string interpolation allows SQL injection. Use parameterized queries.",
                    code_snippet=redact_secrets(stripped),
                )
            )

        # 2. General SAST rules
        for rule in SECURITY_RULES:
            if rule["id"] == "CWE-89" and f_match:
                continue
            if rule["id"] == "CWE-502" and "SafeLoader" in line:
                continue
            if re.search(rule["pattern"], line, re.IGNORECASE):
                raw_findings.append(
                    Finding(
                        file_path=file_path,
                        line_number=line_idx,
                        vulnerability_type=rule["name"],
                        owasp_category=rule["owasp"],
                        cwe_id=rule["id"],
                        severity=rule["severity"],
                        confidence=0.85,
                        description=rule["description"],
                        explanation=rule["explanation"],
                        code_snippet=redact_secrets(stripped),
                    )
                )

        # 3. Context-aware secret detection (ignores os.getenv("OPENROUTER_API_KEY") refs)
        if not _is_env_reference_line(line):
            fallback_match = _ENV_FALLBACK_LITERAL_RE.search(line)
            token_match = _KNOWN_TOKEN_LITERAL_RE.search(line)
            assign_match = _LITERAL_SECRET_RE.search(line)
            if token_match or assign_match or fallback_match:
                matched_val = (
                    token_match.group(1)
                    if token_match
                    else assign_match.group("val")
                    if assign_match
                    else fallback_match.group(1)
                )
                var_name = assign_match.group("name") if assign_match else ""
                if not _is_placeholder_secret(matched_val, var_name):
                    is_test_file = any(tok in file_path.lower() for tok in ("test", "fixture", "spec", "mock"))
                    sev = SeverityLevel.HIGH if is_test_file and not token_match else SeverityLevel.CRITICAL
                    note = (
                        " Even in test files, verify this is synthetic and never reuse real credentials; rotate if exposed."
                        if is_test_file
                        else " Remove from source code, load via environment variables, and rotate the exposed credential immediately."
                    )
                    raw_findings.append(
                        Finding(
                            file_path=file_path,
                            line_number=line_idx,
                            vulnerability_type="Hardcoded Credentials",
                            owasp_category=OWASPCategory.A07_AUTHENTICATION_FAILURES,
                            cwe_id="CWE-798",
                            severity=sev,
                            confidence=0.92 if token_match else 0.85,
                            description="Hardcoded secret or credential literal detected in source code.",
                            explanation=(
                                "Storing plaintext credentials in repository files exposes them to unauthorized readers and automated scanners."
                                + note
                            ),
                            code_snippet=redact_secrets(stripped),
                        )
                    )

    return deduplicate_findings(raw_findings)


def deduplicate_findings(findings: list[Finding]) -> list[Finding]:
    """Deduplicate findings by normalized (file_path, line_number, cwe_id/type) keeping highest confidence."""
    deduped: dict[tuple[str, int, str], Finding] = {}
    for finding in findings:
        norm_path = (finding.file_path or "").lstrip("./")
        key = (
            norm_path,
            int(finding.line_number or 0),
            (finding.cwe_id or finding.vulnerability_type or "").upper(),
        )
        existing = deduped.get(key)
        if existing is None or finding.confidence > existing.confidence:
            deduped[key] = finding

    severity_rank = {
        SeverityLevel.CRITICAL: 0,
        SeverityLevel.HIGH: 1,
        SeverityLevel.MEDIUM: 2,
        SeverityLevel.LOW: 3,
    }
    return sorted(
        deduped.values(),
        key=lambda f: (severity_rank.get(f.severity, 5), f.file_path, f.line_number),
    )


def run_deterministic_static_scan(
    local_repo_path: str, file_tree: list[str]
) -> tuple[list[Finding], dict[str, Any]]:
    """Run memory-bounded deterministic SAST + AST + secret scan across repository files."""
    all_findings: list[Finding] = []
    scanned_files = 0
    files_with_findings: set[str] = set()
    languages_detected: set[str] = set()

    for rel_path in file_tree:
        full_path = os.path.join(local_repo_path, rel_path)
        if not os.path.exists(full_path):
            continue
        _, ext = os.path.splitext(rel_path)
        if ext:
            languages_detected.add(ext.lstrip(".").lower())
        try:
            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError:
            continue
        if not content.strip():
            continue
        scanned_files += 1
        file_findings = scan_file_heuristics(rel_path, content)
        if file_findings:
            files_with_findings.add(rel_path)
            all_findings.extend(file_findings)

    deduped = deduplicate_findings(all_findings)
    stats = {
        "scanned_files": scanned_files,
        "raw_findings_count": len(all_findings),
        "deduplicated_findings_count": len(deduped),
        "files_with_findings": sorted(files_with_findings),
        "languages_detected": sorted(languages_detected),
    }
    return deduped, stats
