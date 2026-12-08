"""Deterministic Static & Secret Security Engine (Regex + Python AST, 512MB-safe)."""

import ast
import json
import os
import re
import shutil
import signal
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from ai.security.schemas import Finding, SeverityLevel, OWASPCategory
from ai.utils.redaction import redact_secrets

STATIC_SUBPROCESS_TIMEOUT_SECONDS = int(os.environ.get("STATIC_SUBPROCESS_TIMEOUT_SECONDS", "25"))
MAX_SCAN_LINE_CHARS = 2000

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


def scan_file_heuristics(
    file_path: str, content: str, malformed_files: Optional[list[str]] = None
) -> list[Finding]:
    """Run deterministic secret, pattern, and AST static scan on a single file (deduplicated)."""
    raw_findings: list[Finding] = []
    lines = content.splitlines()

    if file_path.lower().endswith(".py"):
        try:
            ast.parse(content, filename=file_path)
            raw_findings.extend(_scan_python_ast(file_path, content))
        except SyntaxError:
            if malformed_files is not None and file_path not in malformed_files:
                malformed_files.append(file_path)

    for line_idx, line in enumerate(lines, start=1):
        # Bound line length to prevent regex backtracking on minified bundles
        bounded_line = line[:MAX_SCAN_LINE_CHARS] if len(line) > MAX_SCAN_LINE_CHARS else line
        stripped = bounded_line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("//"):
            continue

        # 1. f-string SQL query assignment
        f_match = re.search(
            r"([a-zA-Z0-9_]+)\s*=\s*f[\"'].*(SELECT|INSERT|UPDATE|DELETE)",
            bounded_line,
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
            if rule["id"] == "CWE-502" and "SafeLoader" in bounded_line:
                continue
            if re.search(rule["pattern"], bounded_line, re.IGNORECASE):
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
        if not _is_env_reference_line(bounded_line):
            fallback_match = _ENV_FALLBACK_LITERAL_RE.search(bounded_line)
            token_match = _KNOWN_TOKEN_LITERAL_RE.search(bounded_line)
            assign_match = _LITERAL_SECRET_RE.search(bounded_line)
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


def _run_bounded_scanner_subprocess(
    cmd: list[str],
    cwd: str,
    timeout: int,
) -> dict[str, Any]:
    """Run external SAST subprocess with process-group kill on timeout and bounded output capture."""
    started_at = datetime.now(timezone.utc).isoformat()
    start_mono = time.monotonic()
    popen_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "errors": "replace",
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    timed_out = False
    try:
        stdout_txt, stderr_txt = proc.communicate(timeout=timeout)
        exit_code: Optional[int] = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass
        stdout_txt, stderr_txt = proc.communicate()
        exit_code = -1

    return {
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "duration_ms": round((time.monotonic() - start_mono) * 1000),
        "command": " ".join(cmd[:6]) + (" ..." if len(cmd) > 6 else ""),
        "working_dir": cwd,
        "exit_code": exit_code,
        "stdout": redact_secrets(stdout_txt or ""),
        "stderr": redact_secrets(stderr_txt or ""),
        "timed_out": timed_out,
    }


def _map_bandit_severity(sev_str: str) -> SeverityLevel:
    upper = (sev_str or "").upper()
    if upper == "HIGH":
        return SeverityLevel.HIGH
    if upper == "MEDIUM":
        return SeverityLevel.MEDIUM
    return SeverityLevel.LOW


def _run_bandit_scanner(
    local_repo_path: str,
    py_rel_paths: list[str],
    existing_keys: set[tuple[str, int]],
    timeout: int,
) -> tuple[list[Finding], dict[str, Any]]:
    """Run bounded Bandit CLI over discovered Python files when binary is installed."""
    bandit_bin = shutil.which("bandit")
    if not py_rel_paths:
        return [], {
            "scanner": "bandit",
            "status": "SKIPPED",
            "reason": "No Python files discovered in repository.",
            "input_files_count": 0,
            "findings_count": 0,
            "timed_out": False,
        }
    if not bandit_bin:
        return [], {
            "scanner": "bandit",
            "status": "SKIPPED",
            "reason": "Bandit CLI is not installed in runtime environment.",
            "input_files_count": len(py_rel_paths),
            "findings_count": 0,
            "timed_out": False,
        }

    bounded_targets = py_rel_paths[:200]
    cmd = [bandit_bin, "-q", "-f", "json", *bounded_targets]
    res = _run_bounded_scanner_subprocess(cmd, cwd=local_repo_path, timeout=timeout)
    findings: list[Finding] = []
    status_str = "TIMED_OUT" if res["timed_out"] else "COMPLETED"

    if not res["timed_out"] and res["stdout"].strip().startswith("{"):
        try:
            payload = json.loads(res["stdout"])
            for item in payload.get("results") or []:
                raw_fn = item.get("filename") or ""
                rel_fn = os.path.relpath(raw_fn, local_repo_path) if os.path.isabs(raw_fn) else raw_fn.lstrip("./")
                lineno = int(item.get("line_number") or 1)
                cwe_num = (item.get("issue_cwe") or {}).get("id")
                cwe_id = f"CWE-{cwe_num}" if cwe_num else (item.get("test_id") or "BANDIT")
                # Skip exact-line duplicate when in-process rules already flagged same line for secrets/SQLi/exec
                if (rel_fn, lineno) in existing_keys and item.get("test_id") in ("B105", "B106", "B107", "B608", "B602", "B301"):
                    continue
                conf_map = {"HIGH": 0.9, "MEDIUM": 0.75, "LOW": 0.55}
                findings.append(
                    Finding(
                        file_path=rel_fn,
                        line_number=lineno,
                        vulnerability_type=item.get("test_name", "Bandit Finding").replace("_", " ").title(),
                        owasp_category=OWASPCategory.A03_INJECTION if cwe_num in (78, 89, 94, 95) else OWASPCategory.OTHER,
                        cwe_id=cwe_id,
                        severity=_map_bandit_severity(item.get("issue_severity", "MEDIUM")),
                        confidence=conf_map.get((item.get("issue_confidence") or "MEDIUM").upper(), 0.75),
                        description=item.get("issue_text") or "Security issue flagged by Bandit.",
                        explanation=item.get("issue_text") or "Remediate security warning identified by Bandit.",
                        code_snippet=redact_secrets((item.get("code") or "").strip()[:300]),
                    )
                )
        except Exception as parse_exc:
            status_str = "FAILED"
            res["stderr"] = f"{res['stderr']}\nBandit JSON parse error: {parse_exc}".strip()
    elif not res["timed_out"] and res["exit_code"] not in (0, 1):
        status_str = "FAILED"

    telemetry = {
        "scanner": "bandit",
        "status": status_str,
        "started_at": res["started_at"],
        "completed_at": res["completed_at"],
        "duration_ms": res["duration_ms"],
        "command": res["command"],
        "working_dir": res["working_dir"],
        "input_files_count": len(bounded_targets),
        "exit_code": res["exit_code"],
        "stdout_sample": res["stdout"][:500],
        "stderr_sample": res["stderr"][:500],
        "timed_out": res["timed_out"],
        "findings_count": len(findings),
    }
    return findings, telemetry


def _run_semgrep_scanner(local_repo_path: str, file_count: int, timeout: int) -> dict[str, Any]:
    """Run bounded Semgrep CLI only when configured with local rules."""
    semgrep_bin = shutil.which("semgrep")
    local_cfg = next(
        (
            p for p in (
                os.path.join(local_repo_path, ".semgrep.yml"),
                os.path.join(local_repo_path, ".semgrep"),
            )
            if os.path.exists(p)
        ),
        None,
    )
    if not semgrep_bin or not local_cfg:
        return {
            "scanner": "semgrep",
            "status": "SKIPPED",
            "reason": "No local .semgrep.yml configuration found." if semgrep_bin else "Semgrep CLI not installed.",
            "input_files_count": file_count,
            "findings_count": 0,
            "timed_out": False,
        }
    cmd = [semgrep_bin, "--config", local_cfg, "--metrics=off", "--json", "--quiet", "."]
    res = _run_bounded_scanner_subprocess(cmd, cwd=local_repo_path, timeout=timeout)
    findings_count = 0
    status_str = "TIMED_OUT" if res["timed_out"] else "COMPLETED"
    if not res["timed_out"]:
        if res["stdout"].strip().startswith("{"):
            try:
                findings_count = len(json.loads(res["stdout"]).get("results") or [])
            except Exception:
                status_str = "FAILED"
        else:
            status_str = "FAILED"
    return {
        "scanner": "semgrep",
        "status": status_str,
        "started_at": res["started_at"],
        "completed_at": res["completed_at"],
        "duration_ms": res["duration_ms"],
        "command": res["command"],
        "working_dir": res["working_dir"],
        "input_files_count": file_count,
        "exit_code": res["exit_code"],
        "stdout_sample": res["stdout"][:500],
        "stderr_sample": res["stderr"][:500],
        "timed_out": res["timed_out"],
        "findings_count": findings_count,
    }


def run_deterministic_static_scan(
    local_repo_path: str,
    file_tree: list[str],
    on_progress: Optional[Callable[[int, int, str, int], None]] = None,
    subprocess_timeout: Optional[int] = None,
) -> tuple[list[Finding], dict[str, Any]]:
    """Run memory-bounded deterministic SAST + AST + Bandit/Semgrep scans with telemetry."""
    all_findings: list[Finding] = []
    scanned_files = 0
    total_files = len(file_tree)
    files_with_findings: set[str] = set()
    languages_detected: set[str] = set()
    malformed_files: list[str] = []
    scanners_telemetry: list[dict[str, Any]] = []

    ast_start_iso = datetime.now(timezone.utc).isoformat()
    ast_start_mono = time.monotonic()

    for idx, rel_path in enumerate(file_tree, start=1):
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
        file_findings = scan_file_heuristics(rel_path, content, malformed_files=malformed_files)
        if file_findings:
            files_with_findings.add(rel_path)
            all_findings.extend(file_findings)
        if on_progress is not None:
            on_progress(idx, total_files, rel_path, len(all_findings))

    scanners_telemetry.append({
        "scanner": "python_ast_and_rules",
        "status": "COMPLETED",
        "started_at": ast_start_iso,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "duration_ms": round((time.monotonic() - ast_start_mono) * 1000),
        "command": "in-process ast.parse + secret/SAST rules",
        "working_dir": local_repo_path,
        "input_files_count": scanned_files,
        "exit_code": 0,
        "timed_out": False,
        "findings_count": len(all_findings),
        "malformed_syntax_files": malformed_files,
    })

    # Run bounded subprocess Bandit & Semgrep scanners
    existing_keys = {(f.file_path.lstrip("./"), int(f.line_number or 0)) for f in all_findings}
    py_rel_paths = [p for p in file_tree if p.lower().endswith(".py")]
    timeout_val = subprocess_timeout if subprocess_timeout is not None else STATIC_SUBPROCESS_TIMEOUT_SECONDS

    bandit_findings, bandit_tel = _run_bandit_scanner(
        local_repo_path, py_rel_paths, existing_keys, timeout=timeout_val
    )
    scanners_telemetry.append(bandit_tel)
    for bf in bandit_findings:
        files_with_findings.add(bf.file_path)
        all_findings.append(bf)

    semgrep_tel = _run_semgrep_scanner(local_repo_path, len(file_tree), timeout=timeout_val)
    scanners_telemetry.append(semgrep_tel)

    deduped = deduplicate_findings(all_findings)
    stats = {
        "scanned_files": scanned_files,
        "raw_findings_count": len(all_findings),
        "deduplicated_findings_count": len(deduped),
        "files_with_findings": sorted(files_with_findings),
        "languages_detected": sorted(languages_detected),
        "malformed_files": malformed_files,
        "scanners": scanners_telemetry,
    }
    return deduped, stats
