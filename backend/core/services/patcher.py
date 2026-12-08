"""Patch generation service."""

import os
import re
import structlog
from core.models import Patch, Vulnerability
from accounts.models import User

logger = structlog.get_logger(__name__)


class PatchGenerationError(Exception):
    """Raised when the configured LLM provider fails to generate a real patch."""

    def __init__(self, message: str, error_code: str = "AI_PATCH_FAILED", retryable: bool = True, provider: str = "openrouter"):
        self.error_code = error_code
        self.retryable = retryable
        self.provider = provider
        super().__init__(message)


def _normalize_unified_diff(diff_text: str, file_path: str) -> str:
    """Normalize LLM unified diff headers & hunk counts so `git apply` parses them cleanly."""
    if not diff_text or not isinstance(diff_text, str):
        return ""
    lines = diff_text.replace("\r\n", "\n").splitlines()
    normalized: list[str] = []
    i = 0
    hunk_re = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$")
    has_file_headers = any(l.startswith("--- ") for l in lines) and any(l.startswith("+++ ") for l in lines)
    if not has_file_headers:
        clean_path = (file_path or "file").lstrip("/")
        normalized.extend([f"--- a/{clean_path}", f"+++ b/{clean_path}"])

    while i < len(lines):
        line = lines[i]
        m = hunk_re.match(line)
        if not m:
            normalized.append(line)
            i += 1
            continue

        old_start = int(m.group(1))
        new_start = int(m.group(2))
        suffix = m.group(3) or ""
        i += 1
        hunk_body: list[str] = []
        old_count = 0
        new_count = 0
        while i < len(lines):
            cur = lines[i]
            if hunk_re.match(cur) or cur.startswith("diff --git ") or cur.startswith("--- ") or cur.startswith("+++ "):
                break
            if cur.startswith("-"):
                old_count += 1
                hunk_body.append(cur)
            elif cur.startswith("+"):
                new_count += 1
                hunk_body.append(cur)
            elif cur.startswith("\\"):
                hunk_body.append(cur)
            else:
                old_count += 1
                new_count += 1
                hunk_body.append(cur if cur.startswith(" ") else f" {cur}")
            i += 1

        normalized.append(f"@@ -{old_start},{old_count} +{new_start},{new_count} @@{suffix}")
        normalized.extend(hunk_body)

    out = "\n".join(normalized)
    if out and not out.endswith("\n"):
        out += "\n"
    return out


class GitPatchService:
    @staticmethod
    def generate_patch(vulnerability: Vulnerability):
        """Calls AI patch agent, validates, and creates Patch record."""
        from ai.patches.agent import PatchAgent, PatchValidation
        
        # 1. Locate Code
        repo = vulnerability.scan.repository
        zip_upload = repo.zip_uploads.filter(status='COMPLETED').order_by('-created_at').first()
        
        code_context = ""
        full_path = ""
        if zip_upload and zip_upload.extracted_path:
            full_path = os.path.join(zip_upload.extracted_path, vulnerability.file_path.lstrip('/'))
            if os.path.exists(full_path):
                try:
                    with open(full_path, 'r', encoding='utf-8') as f:
                        lines = f.readlines()
                        start_line = max(0, vulnerability.line_start - 101)
                        end_line = min(len(lines), vulnerability.line_end + 100)
                        code_context = "".join(lines[start_line:end_line])
                except Exception as e:
                    logger.error("failed_to_read_vulnerable_file", error=str(e))
            else:
                logger.warning("vulnerable_file_not_found", path=full_path)
        
        # Fallback to persisted repository context before single-line snippet
        if not code_context:
            code_context = (getattr(vulnerability, "code_context", "") or "").strip() or vulnerability.snippet

        # 2. Invoke AI Agent
        agent = PatchAgent()
        response, metadata = agent.generate_patch(
            vulnerability_title=vulnerability.title,
            description=vulnerability.description,
            severity=vulnerability.severity,
            cwe_id=vulnerability.cwe_id or "Unknown",
            owasp_category=vulnerability.owasp_category or "Unknown",
            file_path=vulnerability.file_path,
            line_number=vulnerability.line_start,
            code_context=code_context
        )

        if metadata.get("status") != "success":
            raise PatchGenerationError(
                message=metadata.get("reason", "LLM provider failed to generate patch."),
                error_code=metadata.get("error_code", "AI_PATCH_FAILED"),
                retryable=metadata.get("retryable", True),
                provider=metadata.get("provider", agent.provider),
            )
        
        # 3. Real Validation Logic (never fabricate True for unexecuted checks)
        compilation_passed = None
        bandit_passed = None
        semgrep_passed = None
        syntax_passed = None
        is_fallback = metadata.get("status") != "success"

        if not is_fallback and response.patch:
            target_ext = os.path.splitext(vulnerability.file_path or "")[1].lower()
            if target_ext == ".py" or vulnerability.file_path.endswith(".py"):
                import textwrap
                dedented_patch = textwrap.dedent(response.patch)
                try:
                    import ast
                    ast.parse(dedented_patch)
                    syntax_passed = True
                except SyntaxError:
                    syntax_passed = False

                try:
                    from core.services.verifier import SandboxVerificationService
                    b_passed, _b_log, b_code = SandboxVerificationService.run_bandit_local(dedented_patch)
                    if b_code != -2:  # -2 means bandit CLI not installed
                        bandit_passed = b_passed
                except Exception as ver_exc:
                    logger.warning("patcher.local_bandit_skipped", error=str(ver_exc))

        executed_results = [r for r in (syntax_passed, bandit_passed, semgrep_passed, compilation_passed) if r is not None]
        if is_fallback:
            validation_status = "NOT_RUN"
        elif any(r is False for r in executed_results):
            validation_status = "FAILED"
        elif executed_results and all(r is True for r in executed_results):
            validation_status = "VERIFIED"
        else:
            validation_status = "NOT_RUN"

        # Override AI's self-reported validation with actual backend execution truth
        response.validation = PatchValidation(
            semgrep_passed=semgrep_passed,
            bandit_passed=bandit_passed,
            syntax_passed=syntax_passed,
            compilation_passed=compilation_passed,
            status=validation_status,
        )

        normalized_diff = _normalize_unified_diff(response.diff, vulnerability.file_path)
        response.diff = normalized_diff or response.diff

        # 4. Save Patch
        ai_response_dict = response.model_dump()
        from ai.security.report_generator import generate_fallback_fix
        ai_response_dict["fallback_fix"] = generate_fallback_fix(vulnerability)
        ai_response_dict["metadata"] = metadata

        patch_status = 'REJECTED' if validation_status == 'FAILED' else 'GENERATED'
        patch = Patch.objects.create(
            vulnerability=vulnerability,
            suggested_by_agent='PatchAgent',
            diff_content=response.diff,
            explanation=response.reasoning,
            ai_response_json=ai_response_dict,
            status=patch_status,
        )
        return patch

    @staticmethod
    def create_github_pull_request(patch: Patch, user: User) -> str:
        """Transforms a verified/generated patch into an opened GitHub Pull Request."""
        from rest_framework.exceptions import ValidationError

        if patch.status not in ('VERIFIED', 'GENERATED'):
            raise ValidationError("Cannot open PR for unverified/rejected patch.")

        from github import Github
        from github.GithubException import GithubException
        from config.env import settings

        token = (settings.github_token or os.environ.get("GITHUB_TOKEN", "")).strip()
        if not token:
            raise ValidationError("GitHub token is not configured. Set GITHUB_TOKEN to create pull requests.")

        try:
            g = Github(token)
            repo = g.get_repo(patch.vulnerability.scan.repository.full_name)
            pr = repo.create_pull(
                title=patch.ai_response_json.get("pr_title", f"Security Fix: {patch.vulnerability.title}") if patch.ai_response_json else f"Security Fix: {patch.vulnerability.title}",
                body=patch.ai_response_json.get("pr_description", patch.explanation) if patch.ai_response_json else patch.explanation,
                head="securecode-ai-fix",
                base=patch.vulnerability.scan.repository.default_branch
            )
            pr_url = pr.html_url
        except GithubException as e:
            err_msg = e.data.get("message", str(e)) if isinstance(getattr(e, "data", None), dict) else str(e)
            raise ValidationError(f"GitHub PR creation failed ({e.status}): {err_msg}") from e

        patch.status = 'PR_OPENED'
        patch.pull_request_url = pr_url
        patch.save()
        return pr_url
