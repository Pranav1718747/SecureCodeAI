"""Streaming Agent Implementation.

Processes bounded batches of prioritized source files, enforces wall-clock and retry
budgets, persists new deduplicated findings + heartbeats to PostgreSQL, and streams
non-blocking WebSocket updates (capped at 2s timeout so Redis never hangs the worker).
"""

import asyncio
import os
import time
from typing import Any
from asgiref.sync import async_to_sync
import structlog

from ai.agents.state import WorkflowState, AgentError
from ai.security.agent import SecurityAgent, STOP_REMAINING_LLM_CODES
from ai.security.detectors import deduplicate_findings
from ai.knowledge.agent import KnowledgeAgent
from ai.critic.agent import CriticAgent
from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)

# Bounded batch size tuned for Render 512 MB RAM and provider TPM limits
BATCH_SIZE = 3
WS_SEND_TIMEOUT_SECONDS = 2.0


def _ws_group_send_bounded(scan_id: str, payload: dict[str, Any]) -> None:
    """Publish WebSocket update with a hard 2s timeout so Redis issues never hang scans."""
    try:
        from channels.layers import get_channel_layer

        channel_layer = get_channel_layer()
        if not channel_layer:
            return

        async def _send():
            await asyncio.wait_for(
                channel_layer.group_send(
                    f"scan_{scan_id}",
                    {"type": "scan_update", "data": payload},
                ),
                timeout=WS_SEND_TIMEOUT_SECONDS,
            )

        async_to_sync(_send)()
    except Exception as exc:
        logger.warning(
            "stream_agent.ws_send_skipped",
            scan_id=str(scan_id),
            error=redact_secrets(str(exc)),
        )


def persist_findings_for_scan(
    *,
    scan_id: str,
    findings: list[Any],
    local_repo_path: str = "",
    file_contents: dict[str, str] | None = None,
    processed_files: int = 0,
    total_files: int = 0,
    scanner_label: str = "AI Analysis",
    emit_ws: bool = True,
) -> tuple[int, int]:
    """Deduplicate against existing scan findings, bulk insert new records, and emit WS event.

    Returns (created_count, duplicate_skipped_count).
    """
    if not findings:
        return 0, 0

    from core.models import Scan, Vulnerability
    from django.db.models import F

    deduped = deduplicate_findings(findings)
    existing_keys = set(
        (
            (fp or "").lstrip("./"),
            int(ls or 0),
            (cwe or "").upper(),
            (title or "").lower(),
        )
        for fp, ls, cwe, title in Vulnerability.objects.filter(scan_id=scan_id).values_list(
            "file_path", "line_start", "cwe_id", "title"
        )
    )

    def get_language(file_path: str) -> str:
        ext = file_path.split(".")[-1].lower() if "." in file_path else ""
        return {
            "py": "python", "js": "javascript", "jsx": "javascript",
            "ts": "typescript", "tsx": "typescript", "java": "java",
            "go": "go", "rs": "rust", "c": "c", "cpp": "cpp",
            "h": "c", "hpp": "cpp", "cs": "csharp", "rb": "ruby",
            "php": "php", "swift": "swift", "kt": "kotlin",
            "scala": "scala", "sh": "bash", "bash": "bash",
        }.get(ext, "plaintext")

    scan = Scan.objects.get(id=scan_id)
    vuln_objects = []
    skipped_dupes = 0
    contents_cache = dict(file_contents or {})

    for finding in deduped:
        norm_path = (finding.file_path or "").lstrip("./")
        cwe_val = getattr(finding, "cwe_id", "") or ""
        dedupe_key = (
            norm_path,
            int(finding.line_number or 0),
            cwe_val.upper(),
            (finding.vulnerability_type or "").lower(),
        )
        dedupe_key_by_title = (
            norm_path,
            int(finding.line_number or 0),
            cwe_val.upper(),
        )
        if dedupe_key in existing_keys or any(
            (ek[0], ek[1], ek[2]) == dedupe_key_by_title and ek[2]
            for ek in existing_keys
        ):
            skipped_dupes += 1
            continue
        existing_keys.add(dedupe_key)

        content = ""
        for key, val in contents_cache.items():
            if key == norm_path or key.endswith(norm_path) or norm_path.endswith(key):
                content = val
                break

        if not content and local_repo_path:
            candidate_path = os.path.join(local_repo_path, norm_path)
            if os.path.isfile(candidate_path):
                try:
                    with open(candidate_path, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    contents_cache[norm_path] = content
                except OSError:
                    content = ""

        lines = content.split("\n") if content else []
        line_idx = int(finding.line_number or 1) - 1
        code_context = finding.code_snippet
        context_line_start = int(finding.line_number or 1)
        if lines and 0 <= line_idx < len(lines):
            total_lines = len(lines)
            if total_lines < 300:
                start_idx, end_idx = 0, total_lines
            else:
                start_idx = max(0, line_idx - 100)
                end_idx = min(total_lines, line_idx + 101)
            code_context = "\n".join(lines[start_idx:end_idx])
            context_line_start = start_idx + 1

        safe_snippet = redact_secrets(finding.code_snippet)
        safe_context = redact_secrets(code_context)

        vuln_objects.append(
            Vulnerability(
                scan=scan,
                cwe_id=cwe_val,
                owasp_category=(
                    finding.owasp_category.value
                    if hasattr(finding.owasp_category, "value")
                    else str(finding.owasp_category)
                ),
                title=finding.vulnerability_type,
                description=redact_secrets(
                    f"{finding.description}\n\nExplanation: {finding.explanation}"
                ),
                severity=(
                    finding.severity.value
                    if hasattr(finding.severity, "value")
                    else str(finding.severity)
                ),
                confidence_score=finding.confidence,
                file_path=finding.file_path,
                line_start=int(finding.line_number or 1),
                line_end=int(finding.line_number or 1),
                snippet=safe_snippet,
                code_context=safe_context,
                language=get_language(finding.file_path),
                context_line_start=context_line_start,
            )
        )

    if not vuln_objects:
        return 0, skipped_dupes

    created_vulns = Vulnerability.objects.bulk_create(vuln_objects)
    Scan.objects.filter(id=scan_id).update(
        total_vulnerabilities=F("total_vulnerabilities") + len(created_vulns)
    )

    if emit_ws:
        vuln_data_list = [
            {
                "id": str(v.id),
                "cwe_id": v.cwe_id,
                "owasp_category": v.owasp_category,
                "title": v.title,
                "description": v.description,
                "severity": v.severity,
                "confidence_score": float(v.confidence_score),
                "file_path": v.file_path,
                "line_start": v.line_start,
                "line_end": v.line_end,
                "snippet": v.snippet,
                "code_context": v.code_context,
                "language": v.language,
                "context_line_start": v.context_line_start,
                "is_false_positive": v.is_false_positive,
                "created_at": v.created_at.isoformat() if v.created_at else "",
            }
            for v in created_vulns
        ]
        _ws_group_send_bounded(
            scan_id,
            {
                "type": "batch_vulnerabilities",
                "vulnerabilities": vuln_data_list,
                "scanner": scanner_label,
                "progress": {
                    "processed_files": processed_files,
                    "total_files": total_files,
                },
            },
        )

    return len(created_vulns), skipped_dupes


class StreamAgent:
    """Agent that orchestrates bounded per-batch AI analysis and real-time streaming."""

    def __init__(self):
        self.security_agent = SecurityAgent()
        self.knowledge_agent = KnowledgeAgent()
        self.critic_agent = CriticAgent()

    def _stream_progress(
        self, scan_id: str, file_path: str, processed_files: int, total_files: int
    ) -> None:
        from core.services.state_machine import compute_progress_pct

        pct = compute_progress_pct("AI_ANALYSIS", processed_files, total_files)
        _ws_group_send_bounded(
            scan_id,
            {
                "type": "progress",
                "file": file_path,
                "scanner": "AI Analysis",
                "current_stage": "AI_ANALYSIS",
                "stage": "AI Analysis",
                "progress_pct": pct,
                "progress": {
                    "processed_files": processed_files,
                    "total_files": total_files,
                },
            },
        )

    def run(self, state: WorkflowState) -> dict[str, Any]:
        """Process the next bounded BATCH of files from the queue."""
        if not state.files_to_scan:
            return {}

        from core.services.state_machine import ScanLifecycleManager

        lifecycle = (
            ScanLifecycleManager(state.scan_id)
            if state.scan_id
            else None
        )

        # Honor user cancellation cleanly before starting another batch
        if lifecycle and lifecycle.is_cancelled():
            return {
                "files_to_scan": [],
                "errors": list(state.errors) + [
                    AgentError(
                        agent_name="StreamAgent",
                        error_code="CANCELLED",
                        message="Scan cancelled by user.",
                    )
                ],
            }

        # Enforce AI wall-clock budget so scan always reaches cleanup well before Celery hard limit
        deadline = state.metadata.ai_deadline_epoch
        if deadline is not None and time.monotonic() >= deadline:
            logger.warning(
                "stream_agent.ai_budget_exhausted",
                scan_id=state.scan_id,
                processed_files=state.processed_files,
                total_files=state.total_files,
            )
            updated_meta = state.metadata.model_copy(
                update={
                    "ai_budget_exhausted": True,
                    "skipped_files": sorted(set(state.metadata.skipped_files + list(state.files_to_scan))),
                }
            )
            return {
                "files_to_scan": [],
                "metadata": updated_meta,
                "errors": list(state.errors) + [
                    AgentError(
                        agent_name="StreamAgent",
                        error_code="AI_TIME_BUDGET_EXCEEDED",
                        message="AI Analysis time budget exceeded; finalized with deterministic findings.",
                    )
                ],
            }

        files_to_scan = list(state.files_to_scan)
        batch_files = files_to_scan[:BATCH_SIZE]
        remaining_files = files_to_scan[BATCH_SIZE:]
        processed_files = state.processed_files
        all_findings = list(state.findings)
        all_errors = list(state.errors)
        meta = state.metadata

        logger.info(
            "stream_agent.run.batch_started",
            scan_id=state.scan_id,
            batch_size=len(batch_files),
            remaining=len(remaining_files),
            files=batch_files,
        )

        t_start = time.time()
        skip_remaining_llm = any(e.error_code in STOP_REMAINING_LLM_CODES for e in all_errors)

        if state.scan_id and batch_files:
            self._stream_progress(
                state.scan_id, batch_files[0], processed_files + 1, state.total_files
            )

        try:
            file_contents: dict[str, str] = {}
            for file_path in batch_files:
                full_path = os.path.join(state.local_repo_path, file_path)
                if os.path.exists(full_path):
                    try:
                        with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                            content = f.read()
                        if content.strip():
                            file_contents[file_path] = content
                    except Exception:
                        pass

            batch_findings = []
            batch_failed = False

            if file_contents and not skip_remaining_llm:
                new_findings = self.security_agent.analyze_batch(
                    file_contents,
                    include_heuristics=not state.deterministic_pass_done,
                    scan_id=state.scan_id,
                )
                run_meta = self.security_agent.last_run_meta or {}
                if run_meta.get("truncated_files"):
                    meta = meta.model_copy(
                        update={
                            "truncated_files": sorted(
                                set(meta.truncated_files + list(run_meta["truncated_files"]))
                            )
                        }
                    )
                if run_meta.get("prompt_tokens") or run_meta.get("completion_tokens"):
                    meta = meta.model_copy(
                        update={
                            "total_tokens_used": meta.total_tokens_used
                            + int(run_meta.get("prompt_tokens", 0))
                            + int(run_meta.get("completion_tokens", 0))
                        }
                    )

                if self.security_agent.last_error:
                    err_info = self.security_agent.last_error
                    batch_failed = True
                    retry_delta = int(err_info.get("retry_count") or 0)
                    meta = meta.model_copy(
                        update={
                            "ai_retry_count": meta.ai_retry_count + retry_delta,
                            "ai_batches_failed": meta.ai_batches_failed + 1,
                        }
                    )
                    all_errors.append(
                        AgentError(
                            agent_name="SecurityAgent",
                            error_code=err_info["code"],
                            message=err_info["message"],
                        )
                    )
                    # Stop looping over remaining batches on fatal/rate-limit/connection/quota failures
                    if err_info.get("fatal") or meta.ai_batches_failed >= 2:
                        if remaining_files:
                            meta = meta.model_copy(
                                update={
                                    "skipped_files": sorted(
                                        set(meta.skipped_files + remaining_files)
                                    )
                                }
                            )
                        remaining_files = []
                else:
                    meta = meta.model_copy(
                        update={"ai_batches_completed": meta.ai_batches_completed + 1}
                    )

                for finding in new_findings:
                    result = self.critic_agent.validate_finding(finding)
                    if result.is_valid:
                        batch_findings.append(finding)
                        all_findings.append(finding)
            elif file_contents and not state.deterministic_pass_done:
                from ai.security.detectors import scan_file_heuristics

                for fp, content in file_contents.items():
                    for finding in scan_file_heuristics(fp, content):
                        result = self.critic_agent.validate_finding(finding)
                        if result.is_valid:
                            batch_findings.append(finding)
                            all_findings.append(finding)

            new_processed = processed_files + len(batch_files)

            if state.scan_id:
                if batch_findings:
                    _, dupes = persist_findings_for_scan(
                        scan_id=state.scan_id,
                        findings=batch_findings,
                        local_repo_path=state.local_repo_path,
                        file_contents=file_contents,
                        processed_files=new_processed,
                        total_files=state.total_files,
                        scanner_label="AI Analysis",
                        emit_ws=True,
                    )
                    if dupes:
                        meta = meta.model_copy(
                            update={
                                "deduplicated_findings_removed": meta.deduplicated_findings_removed
                                + dupes
                            }
                        )
                elif batch_files:
                    self._stream_progress(
                        state.scan_id, batch_files[-1], new_processed, state.total_files
                    )

                if lifecycle and not batch_failed:
                    lifecycle.update_ai_heartbeat(
                        processed_files=new_processed,
                        total_files=state.total_files,
                        current_file=batch_files[-1] if batch_files else None,
                        ai_provider=self.security_agent.provider,
                        ai_model=self.security_agent.model_id,
                    )
                elif lifecycle:
                    lifecycle.update_ai_heartbeat(
                        processed_files=new_processed,
                        total_files=state.total_files,
                        ai_provider=self.security_agent.provider,
                        ai_model=self.security_agent.model_id,
                    )

            t_end = time.time()
            logger.info(
                "stream_agent.run.batch_completed",
                scan_id=state.scan_id,
                batch_size=len(batch_files),
                findings_count=len(batch_findings),
                elapsed_seconds=round(t_end - t_start, 2),
            )

        except Exception as e:
            safe_err = redact_secrets(str(e))
            logger.error("stream_agent.run.batch_failed", scan_id=state.scan_id, error=safe_err)
            all_errors.append(
                AgentError(agent_name="StreamAgent", error_code="BATCH_FAILED", message=safe_err)
            )
            new_processed = processed_files + len(batch_files)

        return {
            "files_to_scan": remaining_files,
            "processed_files": new_processed,
            "findings": deduplicate_findings(all_findings),
            "errors": all_errors,
            "metadata": meta,
        }
