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
        
        prompt = f"""Principal AppSec Engineer: generate a minimal, surgical remediation preserving existing formatting, naming, and architecture.

Vulnerability: {vulnerability_title} | Severity: {severity} | CWE: {cwe_id} | OWASP: {owasp_category}
File: {file_path}:{line_number}
Description: {description}

Code context around line {line_number}:
```
{redact_secrets(code_context)}
```

Return JSON matching the schema with:
- secure replacement using exact library APIs and DB placeholder style shown (e.g. `?` for `sqlite3`), including coupled lines and exact indentation
- valid unified Git diff (`diff --git a/{file_path} b/{file_path}`, `--- a/{file_path}`, `+++ b/{file_path}`, accurate `@@ ... @@` hunk headers, and real unchanged context lines).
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
                "patch_agent.generate_patch.failed",
                error_code=e.error_code,
                error=safe_err,
                retry_count=e.retry_count,
                provider=self.provider,
                model_id=self.model_id,
            )
            raise

    def run(self, state: Any) -> dict[str, Any]:
        """LangGraph node interface (if used in a graph)."""
        pass
