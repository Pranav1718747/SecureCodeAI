"""Security Agent Implementation.

Performs OWASP Top 10 and CWE vulnerability analysis over code files using
deterministic AST/secret detectors and bounded multi-provider LLM reasoning.
"""

import os
from typing import Any, Optional
import structlog

from ai.agents.base import BaseAgent, AgentInvocationError
from ai.agents.state import WorkflowState, AgentError
from ai.security.schemas import Finding, SecurityAnalysisResult
from ai.security.detectors import deduplicate_findings, scan_file_heuristics
from ai.prompts.security_prompts import SECURITY_SYSTEM_PROMPT, SECURITY_BATCH_PROMPT
from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)

# Bounded per-file & per-batch prompt budgets for Render 512MB RAM and provider TPM limits
MAX_BATCH_FILE_CHARS = 3000
MAX_BATCH_PROMPT_CHARS = 9500

# Error codes that should immediately halt further LLM batches cleanly
STOP_REMAINING_LLM_CODES = {
    "MISSING_API_KEY",
    "INVALID_API_KEY",
    "ACCESS_DENIED",
    "INSUFFICIENT_QUOTA",
    "MODEL_NOT_FOUND",
    "RESOURCE_NOT_FOUND",
    "RATE_LIMIT",
    "CONNECTION_ERROR",
}


class SecurityAgent(BaseAgent):
    """Security Agent responsible for bounded vulnerability detection across code batches."""

    def __init__(
        self,
        model_id: str = None,
        temperature: float = 0.0,
        region_name: str = "us-east-1",
        confidence_threshold: float = 0.3,
    ) -> None:
        super().__init__(
            model_id=model_id,
            temperature=temperature,
            region_name=region_name,
            max_tokens=2048,
        )
        self.confidence_threshold = confidence_threshold
        self.last_error: Optional[dict[str, Any]] = None
        self.last_run_meta: dict[str, Any] = {}

    def _build_bounded_files_block(
        self,
        files: dict[str, str],
        per_file_char_cap: int = MAX_BATCH_FILE_CHARS,
    ) -> tuple[str, list[str]]:
        """Format files into XML blocks while bounding total prompt size and tracking truncations."""
        truncated_files: list[str] = []
        parts: list[str] = []
        remaining_budget = MAX_BATCH_PROMPT_CHARS

        for file_path, content in files.items():
            safe_content = redact_secrets(content)
            allowed_chars = min(per_file_char_cap, max(600, remaining_budget))
            if len(safe_content) > allowed_chars:
                safe_content = (
                    safe_content[:allowed_chars]
                    + "\n/* [TRUNCATED FOR CONTEXT BUDGET] */"
                )
                truncated_files.append(file_path)
            parts.append(f'<file path="{file_path}">\n{safe_content}\n</file>')
            remaining_budget = max(0, remaining_budget - len(safe_content))

        return "\n\n".join(parts), truncated_files

    def analyze_file_content(
        self, file_path: str, content: str, knowledge_context: Optional[str] = None
    ) -> list[Finding]:
        """Analyze a single code file using deterministic rules and bounded LLM invocation."""
        logger.info("security_agent.analyze_file.started", file_path=file_path)

        findings = scan_file_heuristics(file_path, content)
        _, ext = os.path.splitext(file_path)
        language = ext.lstrip(".") or "plaintext"

        prompt = SECURITY_SYSTEM_PROMPT.format(
            file_path=file_path,
            language=language,
            knowledge_context=knowledge_context or "No additional context.",
            source_code=redact_secrets(content[:MAX_BATCH_FILE_CHARS]),
        )

        self.last_error = None
        try:
            llm_result, meta = self.invoke_with_metadata(
                prompt=prompt, response_schema=SecurityAnalysisResult
            )
            self.last_run_meta = meta
            if llm_result and hasattr(llm_result, "findings"):
                findings.extend(llm_result.findings)
        except AgentInvocationError as e:
            self.last_error = {
                "code": e.error_code,
                "message": redact_secrets(str(e)),
                "fatal": e.error_code in STOP_REMAINING_LLM_CODES,
                "retry_count": e.retry_count,
            }
            logger.warning(
                "security_agent.analyze_file.llm_failed",
                file_path=file_path,
                error_code=e.error_code,
                error=redact_secrets(str(e)),
            )
        except Exception as e:
            self.last_error = {
                "code": "API_ERROR",
                "message": redact_secrets(str(e)),
                "fatal": False,
                "retry_count": 0,
            }
            logger.warning(
                "security_agent.analyze_file.llm_failed",
                file_path=file_path,
                error=redact_secrets(str(e)),
            )

        valid_findings = deduplicate_findings(
            [f for f in findings if f.confidence >= self.confidence_threshold]
        )
        logger.info(
            "security_agent.analyze_file.completed",
            file_path=file_path,
            findings_count=len(valid_findings),
        )
        return valid_findings

    def analyze_batch(
        self,
        files: dict[str, str],
        *,
        include_heuristics: bool = True,
        scan_id: Optional[str] = None,
    ) -> list[Finding]:
        """Analyze multiple files in a bounded LLM request (with context overflow fallback)."""
        if not files:
            return []

        file_paths = list(files.keys())
        logger.info("security_agent.analyze_batch.started", file_count=len(files), files=file_paths)

        all_findings: list[Finding] = []
        if include_heuristics:
            for file_path, content in files.items():
                all_findings.extend(scan_file_heuristics(file_path, content))

        files_block, truncated_files = self._build_bounded_files_block(files)
        prompt = SECURITY_BATCH_PROMPT.format(files_block=files_block)

        self.last_error = None
        self.last_run_meta = {"truncated_files": truncated_files}

        def _call_llm(prompt_text: str):
            return self.invoke_with_metadata(
                prompt=prompt_text,
                response_schema=SecurityAnalysisResult,
                scan_id=scan_id,
            )

        try:
            llm_result, meta = _call_llm(prompt)
            self.last_run_meta = {**meta, "truncated_files": truncated_files}
            if llm_result and hasattr(llm_result, "findings"):
                all_findings.extend(llm_result.findings)
        except AgentInvocationError as e:
            # Automatically retry once with tighter per-file truncation on CONTEXT_OVERFLOW
            if e.error_code == "CONTEXT_OVERFLOW":
                tight_block, tight_truncated = self._build_bounded_files_block(
                    files, per_file_char_cap=1000
                )
                tight_prompt = SECURITY_BATCH_PROMPT.format(files_block=tight_block)
                try:
                    llm_result, meta = _call_llm(tight_prompt)
                    self.last_run_meta = {
                        **meta,
                        "truncated_files": sorted(set(truncated_files + tight_truncated)),
                    }
                    if llm_result and hasattr(llm_result, "findings"):
                        all_findings.extend(llm_result.findings)
                except AgentInvocationError as inner_exc:
                    self.last_error = {
                        "code": inner_exc.error_code,
                        "message": redact_secrets(str(inner_exc)),
                        "fatal": inner_exc.error_code in STOP_REMAINING_LLM_CODES,
                        "retry_count": inner_exc.retry_count,
                    }
            else:
                self.last_error = {
                    "code": e.error_code,
                    "message": redact_secrets(str(e)),
                    "fatal": e.error_code in STOP_REMAINING_LLM_CODES,
                    "retry_count": e.retry_count,
                }
                logger.warning(
                    "security_agent.analyze_batch.llm_failed",
                    file_count=len(files),
                    error_code=e.error_code,
                    error=redact_secrets(str(e)),
                )
        except Exception as e:
            self.last_error = {
                "code": "API_ERROR",
                "message": redact_secrets(str(e)),
                "fatal": False,
                "retry_count": 0,
            }
            logger.warning(
                "security_agent.analyze_batch.llm_failed",
                file_count=len(files),
                error=redact_secrets(str(e)),
            )

        valid_findings = deduplicate_findings(
            [f for f in all_findings if f.confidence >= self.confidence_threshold]
        )

        logger.info(
            "security_agent.analyze_batch.completed",
            file_count=len(files),
            findings_count=len(valid_findings),
        )
        return valid_findings

    def run(self, state: WorkflowState) -> dict[str, Any]:
        """Execute Security Agent node within LangGraph workflow graph."""
        logger.info("security_agent.run.started", repository_id=str(state.repository_id))
        all_findings: list[Finding] = list(state.findings)

        try:
            if state.scan_plan and hasattr(state.scan_plan, "batches"):
                for batch in state.scan_plan.batches:
                    for file_path in batch.files:
                        full_path = os.path.join(state.local_repo_path, file_path)
                        try:
                            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                                content = f.read()
                        except Exception as e:
                            logger.warning("security_agent.read_failed", file=file_path, error=str(e))
                            continue

                        new_findings = self.analyze_file_content(file_path, content)
                        all_findings.extend(new_findings)

            all_findings = deduplicate_findings(all_findings)
            logger.info("security_agent.run.completed", total_findings=len(all_findings))
            return {
                "findings": all_findings,
                "security_retry_count": state.security_retry_count + 1,
            }

        except Exception as e:
            logger.error("security_agent.run.failed", error=redact_secrets(str(e)))
            err = AgentError(
                agent_name="SecurityAgent",
                error_code="ANALYSIS_FAILED",
                message=redact_secrets(str(e)),
            )
            return {"errors": state.errors + [err]}

    def generate_analysis(self, vuln) -> Any:
        """Generate a detailed contextual analysis report for a specific vulnerability."""
        logger.info("security_agent.generate_analysis.started", vuln_title=vuln.title)

        from pydantic import BaseModel, Field

        class AnalysisResponse(BaseModel):
            summary: str = Field(description="A short summary of the vulnerability and where it was found.")
            attack_scenario: str = Field(description="A step-by-step walkthrough of how an attacker could exploit this.")
            business_impact: str = Field(description="The potential business impact of an exploit.")
            compliance_impact: str = Field(description="Any compliance frameworks (SOC2, GDPR, PCI-DSS) violated by this.")
            remediation: str = Field(description="Step-by-step instructions on how to fix the vulnerability.")
            secure_example: str = Field(description="A secure code example for the fix.")
            confidence: int = Field(description="Confidence score (0-100).")

        prompt = f"""You are a Principal Application Security Engineer. Your task is to generate a detailed contextual analysis report for a specific vulnerability.

### Vulnerability Context
- **Title:** {vuln.title}
- **Severity:** {vuln.severity}
- **CWE:** {vuln.cwe_id or 'Unknown'}
- **OWASP:** {vuln.owasp_category or 'Unknown'}
- **File:** {vuln.file_path}
- **Vulnerable Line:** {vuln.line_start}
- **Description:** {vuln.description}

### Snippet
```
{redact_secrets(vuln.snippet)}
```

Generate a deep dive analysis of this specific vulnerability in this specific file.
Output your response as structured JSON matching the provided schema exactly.
"""
        try:
            response, metadata = self.invoke_with_metadata(
                prompt=prompt, response_schema=AnalysisResponse
            )
            logger.info(
                "security_agent.generate_analysis.completed",
                vuln_title=vuln.title,
                retry_count=metadata.get("retry_count", 0),
                latency_ms=metadata.get("latency_ms"),
            )
            return response, {
                **metadata,
                "status": "success",
                "source": metadata.get("source", self.provider),
            }
        except AgentInvocationError as e:
            safe_err = redact_secrets(str(e))
            logger.warning(
                "security_agent.generate_analysis.fallback",
                vuln_title=vuln.title,
                error_code=e.error_code,
                error=safe_err,
                retry_count=e.retry_count,
            )
            from ai.security.report_generator import generate_full_report

            fallback = generate_full_report(vuln)
            return fallback, {
                "status": "fallback",
                "source": "deterministic",
                "reason": f"AI provider unavailable ({e.error_code}) after {e.retry_count} retries: {safe_err}",
                "retry_count": e.retry_count,
            }
