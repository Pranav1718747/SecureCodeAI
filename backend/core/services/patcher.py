"""Patch generation service."""

import os
import re
import tempfile
import structlog
from django.utils import timezone
from ai.agents.base import AgentInvocationError
from ai.utils.redaction import redact_secrets
from core.models import Patch, Vulnerability
from accounts.models import User

logger = structlog.get_logger(__name__)


class PatchGenerationError(Exception):
    """Raised when the configured LLM provider fails to generate a real patch."""

    def __init__(
        self,
        message: str,
        error_code: str = "AI_PATCH_FAILED",
        retryable: bool = True,
        provider: str = "openrouter",
        details: dict | None = None,
    ):
        self.error_code = error_code
        self.retryable = retryable
        self.provider = provider
        self.details = details or {}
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


def _validate_real_diff_payload(diff_text: str, target_file_path: str) -> None:
    """Reject empty diffs, explanatory prose pretending to be diffs, wrong-file diffs, and no-ops."""
    text = (diff_text or "").strip()
    if not text or "@@" not in text:
        raise PatchGenerationError(
            message="LLM returned an empty or malformed patch without unified diff hunks.",
            error_code="INVALID_PATCH_OUTPUT",
            retryable=True,
        )

    lines = text.splitlines()
    hunk_headers = [l for l in lines if re.match(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@", l)]
    if not hunk_headers:
        raise PatchGenerationError(
            message="LLM response did not contain a valid unified diff hunk header.",
            error_code="INVALID_PATCH_OUTPUT",
            retryable=True,
        )

    removed = [l[1:] for l in lines if l.startswith("-") and not l.startswith("--- ")]
    added = [l[1:] for l in lines if l.startswith("+") and not l.startswith("+++ ")]
    if not removed and not added:
        raise PatchGenerationError(
            message="Generated diff contains no code additions or deletions.",
            error_code="INVALID_PATCH_OUTPUT",
            retryable=True,
        )
    if removed == added:
        raise PatchGenerationError(
            message="Generated patch makes no actual code changes.",
            error_code="INVALID_PATCH_OUTPUT",
            retryable=True,
        )

    if any(marker in text for marker in ("# Fallback fixed code", "fallback fix")):
        raise PatchGenerationError(
            message="Generated patch contained forbidden fallback placeholder text.",
            error_code="INVALID_PATCH_OUTPUT",
            retryable=True,
        )

    clean_target = (target_file_path or "").lstrip("./")
    target_name = os.path.basename(clean_target)
    diff_files: list[str] = []
    for l in lines:
        if l.startswith("--- ") or l.startswith("+++ "):
            p = l[4:].strip().split("\t")[0]
            if p == "/dev/null":
                continue
            if p.startswith(("a/", "b/")):
                p = p[2:]
            diff_files.append(p.lstrip("./"))
    if diff_files and clean_target:
        matches_target = any(
            df == clean_target or (target_name and os.path.basename(df) == target_name)
            for df in diff_files
        )
        if not matches_target:
            raise PatchGenerationError(
                message=f"Generated patch targets unexpected file ({', '.join(diff_files)}) instead of {clean_target}.",
                error_code="INVALID_PATCH_OUTPUT",
                retryable=True,
            )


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
                        start_line = max(0, vulnerability.line_start - 46)
                        end_line = min(len(lines), vulnerability.line_end + 45)
                        code_context = "".join(lines[start_line:end_line])
                except Exception as e:
                    logger.error("failed_to_read_vulnerable_file", error=str(e))
            else:
                logger.warning("vulnerable_file_not_found", path=full_path)
        
        # Fallback to cloned repo source or persisted repository context before single-line snippet
        if not code_context and getattr(repo, "clone_url", ""):
            clone_url = (repo.clone_url or "").strip()
            if clone_url.startswith(("http://", "https://", "file://", "/")):
                try:
                    from core.services.vcs import GitProvider

                    with tempfile.TemporaryDirectory(prefix="scai_ctx_") as tmp_repo:
                        branch = vulnerability.scan.branch_name or repo.default_branch
                        GitProvider().clone(clone_url, tmp_repo, branch=branch)
                        cand_path = os.path.join(tmp_repo, vulnerability.file_path.lstrip("/"))
                        if os.path.exists(cand_path):
                            with open(cand_path, "r", encoding="utf-8", errors="replace") as f:
                                lines = f.readlines()
                                start_line = max(0, vulnerability.line_start - 46)
                                end_line = min(len(lines), vulnerability.line_end + 45)
                                code_context = "".join(lines[start_line:end_line])
                except Exception as ctx_exc:
                    logger.info("patcher.repo_context_clone_skipped", reason=redact_secrets(str(ctx_exc))[:160])

        if not code_context:
            code_context = (getattr(vulnerability, "code_context", "") or "").strip() or vulnerability.snippet

        # 2. Invoke AI Agent cleanly without any fabricated fallback patches
        agent = PatchAgent()
        try:
            response, metadata = agent.generate_patch(
                vulnerability_title=vulnerability.title,
                description=vulnerability.description,
                severity=vulnerability.severity,
                cwe_id=vulnerability.cwe_id or "Unknown",
                owasp_category=vulnerability.owasp_category or "Unknown",
                file_path=vulnerability.file_path,
                line_number=vulnerability.line_start,
                code_context=code_context,
            )
        except AgentInvocationError as e:
            raise PatchGenerationError(
                message=redact_secrets(str(e)),
                error_code=e.error_code,
                retryable=getattr(e, "is_retryable_failure", False),
                provider=agent.provider,
                details=getattr(e, "details", {}) or {},
            ) from e

        if response is None or metadata.get("status") != "success":
            raise PatchGenerationError(
                message=redact_secrets(metadata.get("reason", "LLM provider failed to generate patch.")),
                error_code=metadata.get("error_code", "AI_PATCH_FAILED"),
                retryable=metadata.get("retryable", True),
                provider=metadata.get("provider", agent.provider),
                details=metadata.get("details") or {},
            )

        normalized_diff = _normalize_unified_diff(response.diff, vulnerability.file_path)
        _validate_real_diff_payload(normalized_diff, vulnerability.file_path)
        response.diff = normalized_diff

        # 3. Save Patch with truthful initial validation state (NOT_RUN)
        response.validation = PatchValidation(
            semgrep_passed=None,
            bandit_passed=None,
            syntax_passed=None,
            compilation_passed=None,
            status="NOT_RUN",
        )
        enriched_meta = {
            **(metadata or {}),
            "provider": (metadata or {}).get("provider") or agent.provider,
            "model_id": (metadata or {}).get("model_id") or agent.model_id,
            "generation_status": "GENERATED",
            "generated_at": timezone.now().isoformat(),
        }
        ai_response_dict = response.model_dump()
        ai_response_dict.pop("fallback_fix", None)
        ai_response_dict["metadata"] = enriched_meta

        patch = Patch.objects.create(
            vulnerability=vulnerability,
            suggested_by_agent='PatchAgent',
            diff_content=response.diff,
            explanation=response.reasoning,
            ai_response_json=ai_response_dict,
            status='GENERATED',
        )

        # 4. Run real isolated-worktree validation against actual repository/source context
        from core.services.verifier import SandboxVerificationService

        SandboxVerificationService.run_verification(patch)
        patch.refresh_from_db()
        return patch

    @staticmethod
    def create_github_pull_request(patch: Patch, user: User) -> str:
        """Transforms a strictly verified patch into an opened GitHub Pull Request."""
        from rest_framework.exceptions import ValidationError

        val_status = ((patch.ai_response_json or {}).get("validation") or {}).get("status")
        if patch.status != 'VERIFIED' or val_status != 'VERIFIED' or not (patch.diff_content or '').strip():
            raise ValidationError("Cannot open PR for unverified, empty, or rejected patch. Validate the patch first.")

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
                head=patch.branch_name or "securecode-ai-fix",
                base=patch.vulnerability.scan.repository.default_branch
            )
            pr_url = pr.html_url
        except GithubException as e:
            err_msg = e.data.get("message", str(e)) if isinstance(getattr(e, "data", None), dict) else str(e)
            raise ValidationError(f"GitHub PR creation failed ({e.status}): {redact_secrets(err_msg)}") from e

        patch.status = 'PR_OPENED'
        patch.pull_request_url = pr_url
        patch.save()
        return pr_url
