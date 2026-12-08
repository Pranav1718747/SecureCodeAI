"""Patch Agent Implementation.

Generates autofix git diffs for identified vulnerabilities using LLMs.
"""

from typing import Any, List, Dict, Optional
import structlog
from pydantic import BaseModel, Field

from ai.agents.base import BaseAgent, AgentInvocationError
from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)


class PatchValidation(BaseModel):
    semgrep_passed: Optional[bool] = Field(default=None)
    bandit_passed: Optional[bool] = Field(default=None)
    syntax_passed: Optional[bool] = Field(default=None)
    compilation_passed: Optional[bool] = Field(default=None)
    status: str = Field(default="NOT_RUN")


class PatchResponse(BaseModel):
    """Pydantic schema for the generated patch matching exactly what frontend expects."""
    summary: str = Field(description="A short summary of the patch.")
    reasoning: str = Field(description="Why this fix was selected and how it removes the vulnerability.")
    patch: str = Field(description="The exact replaced code block (just the replacement).")
    diff: str = Field(description="The unified git diff content fixing the vulnerability.")
    confidence: int = Field(description="AI Confidence score (0-100).")
    breaking_change: bool = Field(description="Whether this patch introduces a breaking change.")
    files_modified: List[str] = Field(description="List of files modified by this patch.")
    validation: PatchValidation = Field(description="Mock validation status from AI (backend will override this with real validation later if needed).")
    commit_message: str = Field(description="A suitable git commit message.")
    pr_title: str = Field(description="A suitable Pull Request title.")
    pr_description: str = Field(description="A suitable Pull Request description.")


class PatchAgent(BaseAgent):
    """AI Agent responsible for generating security remediations."""

    def __init__(self, model_id: str = None):
        super().__init__(model_id=model_id, temperature=0.1)

    def generate_patch(
        self, 
        vulnerability_title: str, 
        description: str,
        severity: str,
        cwe_id: str,
        owasp_category: str,
        file_path: str,
        line_number: int,
        code_context: str
    ) -> PatchResponse:
        """Generate a patch for a specific vulnerability using rich context."""
        logger.info("patch_agent.generate_patch.started", vulnerability_title=vulnerability_title, file=file_path)
        
        prompt = f"""You are a Principal Application Security Engineer. Your task is to generate a secure, production-ready remediation for a vulnerability.

You MUST NEVER rewrite unrelated code. Keep the patch minimal and surgical. You MUST preserve existing formatting, naming conventions, and architecture.

### Vulnerability Context
- **Title:** {vulnerability_title}
- **Severity:** {severity}
- **CWE:** {cwe_id}
- **OWASP:** {owasp_category}
- **File:** {file_path}
- **Vulnerable Line:** {line_number}
- **Description:** {description}

### Actual Repository Code Context (Around Line {line_number})
```
{redact_secrets(code_context)}
```

Generate a secure replacement for the vulnerable code, using the exact library APIs and DB placeholder style shown in the context (for example, `?` for `sqlite3`), including any directly coupled lines such as cursor execution calls, and preserving exact indentation.
Provide a syntactically valid unified Git diff (`diff --git a/{file_path} b/{file_path}`, `--- a/{file_path}`, `+++ b/{file_path}`, accurate `@@ -old_start,old_count +new_start,new_count @@` hunk headers, and real unchanged context lines from the code above).
Output your response as structured JSON matching the provided schema exactly.
"""
        try:
            response, metadata = self.invoke_with_metadata(
                prompt=prompt, response_schema=PatchResponse
            )
            logger.info(
                "patch_agent.generate_patch.completed",
                vulnerability_title=vulnerability_title,
                retry_count=metadata.get("retry_count", 0),
                latency_ms=metadata.get("latency_ms"),
            )
            return response, {**metadata, "status": "success", "source": self.provider}
        except AgentInvocationError as e:
            safe_err = redact_secrets(str(e))
            logger.warning(
                "patch_agent.generate_patch.llm_failed_falling_back_to_mock", 
                error_code=e.error_code,
                error=safe_err,
                retry_count=e.retry_count,
            )
            # Fallback mock matching new schema
            fallback = PatchResponse(
                summary=f"Fixed {vulnerability_title}",
                reasoning="This is a fallback explanation due to an LLM invocation error.",
                patch="# Fallback fixed code\npass",
                diff=f"--- a/{file_path}\n+++ b/{file_path}\n@@ -{line_number} +{line_number} @@\n- # vulnerable code\n+ # fallback fix",
                confidence=50,
                breaking_change=False,
                files_modified=[file_path],
                validation=PatchValidation(),
                commit_message=f"Security: Fix {vulnerability_title}",
                pr_title=f"Fix: {vulnerability_title}",
                pr_description="Automated security patch generated by SecureCode AI fallback."
            )
            return fallback, {
                "status": "fallback",
                "source": "deterministic",
                "provider": self.provider,
                "error_code": e.error_code,
                "retryable": getattr(e, "is_retryable_failure", False),
                "reason": f"{self.provider.upper()} unavailable ({e.error_code}) after {e.retry_count} retries: {safe_err}",
                "retry_count": e.retry_count,
            }

    def run(self, state: Any) -> dict[str, Any]:
        """LangGraph node interface (if used in a graph)."""
        pass
