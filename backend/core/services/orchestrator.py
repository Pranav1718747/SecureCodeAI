"""Scan orchestration and lifecycle service."""

import os
import tempfile
import time
import traceback
from datetime import timedelta
from typing import Optional

import structlog
from django.utils import timezone

from accounts.models import User
from ai.agents.state import WorkflowMetadata, WorkflowState
from ai.agents.stream_agent import persist_findings_for_scan
from ai.security.detectors import run_deterministic_static_scan
from ai.utils.redaction import redact_secrets
from core.models import AgentLog, Repository, Scan, Vulnerability
from core.services.state_machine import (
    ACTIVE_STATUSES,
    ScanLifecycleManager,
    TERMINAL_STATUSES,
    emit_lifecycle_event,
    get_historical_avg_duration_seconds,
)

logger = structlog.get_logger(__name__)

STALE_IN_PROGRESS_MINUTES = 12
STALE_STATIC_HEARTBEAT_SECONDS = 45
STALE_AI_HEARTBEAT_SECONDS = max(90, int(float(os.environ.get("LLM_REQUEST_TIMEOUT_SECONDS", "60"))) + 35)
STALE_QUEUED_MINUTES = 2
AI_WALL_CLOCK_BUDGET_SECONDS = float(os.environ.get("AI_WALL_CLOCK_BUDGET_SECONDS", "150"))


def trigger_scan(repo: Repository, user: User, branch: str = None, commit: str = None) -> Scan:
    """Creates a Scan record (preventing duplicates) and dispatches the Celery task safely."""
    from core.tasks import execute_langgraph_scan

    active_qs = Scan.objects.filter(repository=repo, status__in=list(ACTIVE_STATUSES))
    ScanOrchestrationService.recover_stale_scans(active_qs)

    target_branch = branch or repo.default_branch
    existing_active = (
        Scan.objects.filter(repository=repo, status__in=list(ACTIVE_STATUSES))
        .filter(branch_name__in=[branch, target_branch] if branch is None else [branch])
        .first()
    )
    if existing_active:
        logger.info(
            "trigger_scan.duplicate_prevented",
            scan_id=str(existing_active.id),
            repo_id=str(repo.id),
        )
        return existing_active

    hist_avg = get_historical_avg_duration_seconds(repo.id, getattr(repo, "organization_id", None))
    initial_meta = {"historical_avg_seconds": hist_avg} if hist_avg is not None else {}

    scan = Scan.objects.create(
        repository=repo,
        triggered_by=user,
        trigger_source="MANUAL",
        branch_name=branch,
        commit_hash=commit,
        status="QUEUED",
        current_stage="QUEUED",
        stage_label="Queued",
        progress_pct=0.0,
        ai_status="PENDING",
        last_heartbeat_at=timezone.now(),
        analysis_metadata=initial_meta,
    )

    try:
        task_result = execute_langgraph_scan.apply_async(args=[str(scan.id)])
        Scan.objects.filter(id=scan.id).update(task_id=str(task_result.id))
        scan.task_id = str(task_result.id)
        try:
            AgentLog.objects.create(
                scan=scan,
                agent_name="CeleryDispatcher",
                step_index=0,
                thought=f"Queued task_id={task_result.id}",
            )
        except Exception:
            pass
    except Exception as exc:
        safe_err = redact_secrets(str(exc))
        logger.error("trigger_scan.dispatch_failed", scan_id=str(scan.id), error=safe_err)
        scan.status = "FAILED"
        scan.current_stage = "FAILED"
        scan.stage_label = "Failed"
        scan.progress_pct = 100.0
        scan.ai_status = "FAILED"
        scan.completed_at = timezone.now()
        scan.error_message = f"Unable to dispatch scan to background worker: {safe_err[:250]}"
        scan.save(
            update_fields=[
                "status",
                "current_stage",
                "stage_label",
                "progress_pct",
                "ai_status",
                "completed_at",
                "error_message",
            ]
        )

    return scan


class ScanOrchestrationService:
    def __init__(self, vcs_provider, notifier, file_scanner, ai_orchestrator):
        self.vcs = vcs_provider
        self.notifier = notifier
        self.file_scanner = file_scanner
        self.ai = ai_orchestrator

    @staticmethod
    def recover_stale_scan(scan: Scan) -> Scan:
        """Recover orphaned QUEUED/IN_PROGRESS scans whose heartbeat or deadline elapsed."""
        if scan.status in TERMINAL_STATUSES:
            return scan

        now = timezone.now()
        stale_reason = None
        if scan.status == "IN_PROGRESS":
            heartbeat_ref = scan.last_heartbeat_at or scan.started_at or scan.created_at
            start_ref = scan.started_at or scan.created_at
            hb_limit = (
                STALE_AI_HEARTBEAT_SECONDS
                if scan.current_stage == "AI_ANALYSIS"
                else STALE_STATIC_HEARTBEAT_SECONDS
            )
            if heartbeat_ref and (now - heartbeat_ref) > timedelta(seconds=hb_limit):
                stale_reason = "Background worker heartbeat timed out during analysis (worker restarted or OOM)."
            elif start_ref and (now - start_ref) > timedelta(minutes=STALE_IN_PROGRESS_MINUTES):
                stale_reason = "Scan exceeded maximum execution window without completing."
        elif scan.status == "QUEUED":
            if scan.created_at and (now - scan.created_at) > timedelta(minutes=STALE_QUEUED_MINUTES):
                stale_reason = "Scan remained queued too long; background Celery worker may be unavailable."

        if stale_reason:
            has_findings = scan.total_vulnerabilities > 0 or Vulnerability.objects.filter(scan=scan).exists()
            terminal_status = "PARTIAL_SUCCESS" if has_findings else "FAILED"
            scan.status = terminal_status
            scan.current_stage = terminal_status
            scan.stage_label = "Completed (Partial AI)" if terminal_status == "PARTIAL_SUCCESS" else "Failed"
            scan.progress_pct = 100.0
            scan.ai_status = "FAILED"
            scan.ai_error = stale_reason
            scan.completed_at = now
            scan.error_message = (
                f"{stale_reason} Retained deterministic findings."
                if terminal_status == "PARTIAL_SUCCESS"
                else stale_reason
            )
            scan.save(
                update_fields=[
                    "status",
                    "current_stage",
                    "stage_label",
                    "progress_pct",
                    "ai_status",
                    "ai_error",
                    "completed_at",
                    "error_message",
                ]
            )
            logger.warning(
                "scan.stale_recovered",
                scan_id=str(scan.id),
                terminal_status=terminal_status,
                reason=stale_reason,
            )
        return scan

    @classmethod
    def recover_stale_scans(cls, queryset) -> None:
        """Recover stale QUEUED/IN_PROGRESS scans in the given queryset."""
        for scan in queryset.filter(status__in=list(ACTIVE_STATUSES)):
            cls.recover_stale_scan(scan)

    def execute_scan(self, scan_id: str, task_id: Optional[str] = None):
        """Run full hardened scan lifecycle: Clone -> Static -> Aggregation -> Plan -> AI -> Finalize -> Cleanup."""
        scan = Scan.objects.select_related("repository").get(id=scan_id)
        if scan.status in TERMINAL_STATUSES:
            logger.info("execute_scan.already_terminal", scan_id=str(scan_id), status=scan.status)
            return

        from ai.agents.base import resolve_llm_provider, resolve_llm_model

        resolved_task_id = task_id or scan.task_id
        lifecycle = ScanLifecycleManager(scan_id, notifier=self.notifier, task_id=resolved_task_id)

        temp_dir_obj = None
        final_status = "FAILED"
        final_error: Optional[str] = None
        ai_status_val = "PENDING"
        ai_error_val: Optional[str] = None
        ai_provider_val: Optional[str] = resolve_llm_provider()
        ai_model_val: Optional[str] = resolve_llm_model(ai_provider_val)
        metadata_summary: dict = dict(scan.analysis_metadata or {})
        deterministic_findings_saved = 0
        scan_start_mono = time.monotonic()

        emit_lifecycle_event(
            scan_id=scan_id,
            task_id=resolved_task_id,
            event="SCAN_STARTED",
            stage="QUEUED",
            status="IN_PROGRESS",
            provider=ai_provider_val,
            model=ai_model_val,
        )

        try:
            # Stage 1: Cloning Repository
            lifecycle.transition("CLONING", new_status="IN_PROGRESS", progress_pct=5.0)
            clone_start = time.monotonic()
            repo_url = scan.repository.clone_url or "local://stub"
            branch = scan.branch_name or scan.repository.default_branch
            temp_dir_obj = tempfile.TemporaryDirectory()
            local_repo_path = temp_dir_obj.name
            clone_info = self.vcs.clone(repo_url, local_repo_path, branch) or {}
            if isinstance(clone_info, dict):
                metadata_summary["clone_telemetry"] = clone_info
            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="REPOSITORY_CLONED",
                stage="CLONING",
                status="COMPLETED",
                duration_ms=round((time.monotonic() - clone_start) * 1000),
            )

            if lifecycle.is_cancelled():
                final_status = "CANCELLED"
                final_error = "Scan cancelled by user."
                return

            # Stage 2: Analyzing File Tree
            lifecycle.transition("ANALYZING", progress_pct=15.0)
            if hasattr(self.file_scanner, "generate_file_tree_with_stats"):
                file_tree, file_stats = self.file_scanner.generate_file_tree_with_stats(local_repo_path)
            else:
                file_tree = self.file_scanner.generate_file_tree(local_repo_path)
                file_stats = {"supported_files": len(file_tree), "total_seen_files": len(file_tree)}
            metadata_summary["file_discovery"] = file_stats

            if not file_tree:
                final_status = "FAILED"
                ai_status_val = "SKIPPED"
                final_error = "Repository contains zero supported source files to scan."
                emit_lifecycle_event(
                    scan_id=scan_id,
                    task_id=resolved_task_id,
                    event="ANALYZING_EMPTY_REPOSITORY",
                    stage="ANALYZING",
                    status="FAILED",
                    error=final_error,
                )
                return

            # Stage 3: Deterministic Static Security Scanning (AST/Regex/Bandit/Semgrep)
            lifecycle.transition(
                "STATIC_SCANNING",
                progress_pct=30.0,
                processed_files=0,
                total_files=len(file_tree),
                metadata_patch={
                    "current_file": file_tree[0],
                    "total_repo_files": len(file_tree),
                    "file_discovery": file_stats,
                },
            )
            static_start = time.monotonic()
            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="STATIC_SCAN_STARTED",
                stage="STATIC_SCANNING",
                status="IN_PROGRESS",
                file_count=len(file_tree),
            )

            last_hb_mono = 0.0

            def _on_static_progress(done: int, total: int, cur_file: str, _findings_cnt: int) -> None:
                nonlocal last_hb_mono
                now_m = time.monotonic()
                if done == 1 or done == total or (now_m - last_hb_mono) >= 0.75:
                    last_hb_mono = now_m
                    lifecycle.update_static_heartbeat(
                        processed_files=done,
                        total_files=total,
                        current_file=cur_file,
                    )

            static_findings, static_stats = run_deterministic_static_scan(
                local_repo_path,
                file_tree,
                on_progress=_on_static_progress,
            )
            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="STATIC_SCAN_COMPLETED",
                stage="STATIC_SCANNING",
                status="COMPLETED",
                duration_ms=round((time.monotonic() - static_start) * 1000),
                findings_count=len(static_findings),
                scanners=static_stats.get("scanners"),
            )

            # Stage 4: Findings Aggregation & Immediate Deterministic Persistence
            lifecycle.transition(
                "FINDINGS_AGGREGATION",
                progress_pct=58.0,
                processed_files=len(file_tree),
                total_files=len(file_tree),
                metadata_patch={
                    "current_file": None,
                    "static_scanners": static_stats.get("scanners", []),
                    "malformed_files": static_stats.get("malformed_files", []),
                },
            )
            if static_findings:
                saved_count, dupes_removed = persist_findings_for_scan(
                    scan_id=str(scan.id),
                    findings=static_findings,
                    local_repo_path=local_repo_path,
                    processed_files=static_stats["scanned_files"],
                    total_files=len(file_tree),
                    scanner_label="Static Analysis",
                    emit_ws=True,
                )
                deterministic_findings_saved = saved_count
            else:
                dupes_removed = 0

            metadata_summary.update(
                {
                    "total_repo_files": len(file_tree),
                    "static_scanned_files": static_stats["scanned_files"],
                    "static_findings_saved": deterministic_findings_saved,
                    "static_duplicates_removed": dupes_removed,
                    "languages_detected": static_stats["languages_detected"],
                }
            )
            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="FINDINGS_AGGREGATED",
                stage="FINDINGS_AGGREGATION",
                status="COMPLETED",
                findings_count=deterministic_findings_saved,
            )

            if lifecycle.is_cancelled():
                final_status = "CANCELLED"
                final_error = "Scan cancelled by user."
                return

            # Stage 5: Workflow Planning
            lifecycle.transition(
                "WORKFLOW_PLANNING",
                progress_pct=63.0,
                total_files=len(file_tree),
                metadata_patch=metadata_summary,
            )

            state = WorkflowState(
                repository_id=scan.repository.id,
                scan_id=str(scan.id),
                repository_url=repo_url,
                local_repo_path=local_repo_path,
                branch=branch,
                file_tree=file_tree,
                finding_files=static_stats["files_with_findings"],
                deterministic_pass_done=True,
                findings=list(static_findings),
                metadata=WorkflowMetadata(
                    started_at=timezone.now().isoformat(),
                    provider=ai_provider_val,
                    model_version=ai_model_val,
                    ai_deadline_epoch=time.monotonic() + AI_WALL_CLOCK_BUDGET_SECONDS,
                ),
            )

            # Stage 6: AI Analysis
            ai_start = time.monotonic()
            lifecycle.transition(
                "AI_ANALYSIS",
                progress_pct=65.0,
                ai_status="RUNNING",
                ai_provider=ai_provider_val,
                ai_model=ai_model_val,
            )
            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="AI_ANALYSIS_STARTED",
                stage="AI_ANALYSIS",
                status="RUNNING",
                provider=ai_provider_val,
                model=ai_model_val,
            )

            final_state = self.ai.run_scan(state)

            if getattr(final_state, "metadata", None):
                ai_provider_val = final_state.metadata.provider or ai_provider_val
                ai_model_val = final_state.metadata.model_version or ai_model_val
                metadata_summary.update(
                    {
                        "ai_batches_completed": final_state.metadata.ai_batches_completed,
                        "ai_batches_failed": final_state.metadata.ai_batches_failed,
                        "ai_tokens_used": final_state.metadata.total_tokens_used,
                        "ai_retry_count": final_state.metadata.ai_retry_count,
                        "ai_budget_exhausted": final_state.metadata.ai_budget_exhausted,
                        "truncated_files": final_state.metadata.truncated_files,
                        "skipped_low_priority_files": final_state.metadata.skipped_files,
                        "deduplicated_findings_removed": dupes_removed + final_state.metadata.deduplicated_findings_removed,
                    }
                )

            if lifecycle.is_cancelled():
                final_status = "CANCELLED"
                ai_status_val = "SKIPPED"
                final_error = "Scan cancelled by user."
                return

            if final_state.errors:
                fatal_errs = [
                    e for e in final_state.errors
                    if e.error_code in (
                        "MISSING_API_KEY",
                        "INVALID_API_KEY",
                        "ACCESS_DENIED",
                        "INSUFFICIENT_QUOTA",
                        "MODEL_NOT_FOUND",
                        "RESOURCE_NOT_FOUND",
                        "MALFORMED_RESPONSE",
                    )
                ]
                first_err = fatal_errs[0] if fatal_errs else final_state.errors[0]
                safe_msg = redact_secrets(first_err.message)
                total_saved = Vulnerability.objects.filter(scan_id=scan_id).count()
                ai_error_val = f"({first_err.error_code}): {safe_msg}"

                emit_lifecycle_event(
                    scan_id=scan_id,
                    task_id=resolved_task_id,
                    event="AI_ANALYSIS_FAILED",
                    stage="AI_ANALYSIS",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - ai_start) * 1000),
                    provider=ai_provider_val,
                    model=ai_model_val,
                    retry_count=getattr(final_state.metadata, "ai_retry_count", 0) if getattr(final_state, "metadata", None) else 0,
                    level="warning",
                    error_code=first_err.error_code,
                    error=safe_msg,
                )

                # Graceful Partial Success when deterministic scanners already produced verified findings
                if total_saved > 0:
                    ai_status_val = "DEGRADED"
                    final_status = "PARTIAL_SUCCESS"
                    final_error = (
                        f"AI Analysis degraded ({first_err.error_code}): {safe_msg}. "
                        f"Retained {total_saved} deterministic finding(s)."
                    )
                else:
                    ai_status_val = "FAILED"
                    final_status = "FAILED"
                    final_error = f"AI Analysis Failed ({first_err.error_code}): {safe_msg}"
            else:
                ai_status_val = "COMPLETED"
                final_status = "COMPLETED"
                emit_lifecycle_event(
                    scan_id=scan_id,
                    task_id=resolved_task_id,
                    event="AI_ANALYSIS_COMPLETED",
                    stage="AI_ANALYSIS",
                    status="COMPLETED",
                    duration_ms=round((time.monotonic() - ai_start) * 1000),
                    provider=ai_provider_val,
                    model=ai_model_val,
                )

        except Exception as e:
            safe_err = redact_secrets(str(e))
            logger.error(
                "execute_scan.failed",
                scan_id=str(scan_id),
                error=safe_err,
                traceback=redact_secrets(traceback.format_exc()),
            )
            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="AI_ANALYSIS_FAILED",
                stage="AI_ANALYSIS",
                status="FAILED",
                duration_ms=round((time.monotonic() - scan_start_mono) * 1000),
                provider=ai_provider_val,
                model=ai_model_val,
                level="error",
                error=safe_err,
            )
            total_saved = Vulnerability.objects.filter(scan_id=scan_id).count()
            ai_status_val = "FAILED"
            ai_error_val = safe_err
            if total_saved > 0 and deterministic_findings_saved > 0:
                final_status = "PARTIAL_SUCCESS"
                final_error = f"Analysis degraded ({safe_err}). Retained {total_saved} deterministic finding(s)."
            else:
                final_status = "FAILED"
                final_error = f"Analysis Failed: {safe_err}"

        finally:
            # Stage 7: Guaranteed Finalization & Resource Cleanup
            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="FINALIZATION_STARTED",
                stage="FINALIZING",
                status=final_status,
            )
            try:
                lifecycle.transition(
                    "FINALIZING",
                    progress_pct=98.0,
                    ai_status=ai_status_val,
                    ai_provider=ai_provider_val,
                    ai_model=ai_model_val,
                    ai_error=ai_error_val,
                )
            except Exception as fin_exc:
                logger.warning("execute_scan.finalizing_transition_failed", scan_id=str(scan_id), error=redact_secrets(str(fin_exc)))

            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="CLEANUP_STARTED",
                stage="FINALIZING",
                status=final_status,
            )
            cleanup_error = None
            if temp_dir_obj is not None:
                try:
                    temp_dir_obj.cleanup()
                except Exception as cleanup_exc:
                    cleanup_error = redact_secrets(str(cleanup_exc))
                    logger.warning("execute_scan.cleanup_failed", scan_id=str(scan_id), error=cleanup_error)

            metadata_summary["cleanup_completed"] = cleanup_error is None
            if cleanup_error:
                metadata_summary["cleanup_error"] = cleanup_error
            metadata_summary["total_duration_ms"] = round((time.monotonic() - scan_start_mono) * 1000)

            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="CLEANUP_COMPLETED",
                stage="FINALIZING",
                status="COMPLETED" if cleanup_error is None else "WARNING",
                cleanup_error=cleanup_error,
            )

            # Respect explicit cancellation if set concurrently while scanning
            current_db_status = Scan.objects.filter(id=scan_id).values_list("status", flat=True).first()
            if current_db_status == "CANCELLED":
                final_status = "CANCELLED"
                final_error = final_error or "Scan cancelled by user."

            try:
                lifecycle.transition(
                    final_status,
                    new_status=final_status,
                    progress_pct=100.0,
                    ai_status=ai_status_val,
                    ai_provider=ai_provider_val,
                    ai_model=ai_model_val,
                    ai_error=ai_error_val,
                    error_message=final_error,
                    metadata_patch=metadata_summary,
                )
            except Exception as save_exc:
                logger.error("execute_scan.terminal_save_failed", scan_id=str(scan_id), error=redact_secrets(str(save_exc)))
                Scan.objects.filter(id=scan_id).update(
                    status=final_status,
                    current_stage=final_status,
                    stage_label="Completed (Partial AI)" if final_status == "PARTIAL_SUCCESS" else final_status.title(),
                    progress_pct=100.0,
                    ai_status=ai_status_val,
                    ai_error=ai_error_val,
                    error_message=final_error,
                    completed_at=timezone.now(),
                    last_heartbeat_at=timezone.now(),
                )

            emit_lifecycle_event(
                scan_id=scan_id,
                task_id=resolved_task_id,
                event="SCAN_COMPLETED" if final_status in ("COMPLETED", "PARTIAL_SUCCESS") else "SCAN_FAILED",
                stage=final_status,
                status=final_status,
                duration_ms=metadata_summary["total_duration_ms"],
                provider=ai_provider_val,
                model=ai_model_val,
                retry_count=metadata_summary.get("ai_retry_count", 0),
            )

    @staticmethod
    def cancel_scan(scan: Scan) -> Scan:
        """Idempotently cancel an active scan without losing existing findings."""
        if scan.status in TERMINAL_STATUSES:
            return scan

        now = timezone.now()
        scan.status = "CANCELLED"
        scan.current_stage = "CANCELLED"
        scan.stage_label = "Cancelled"
        scan.progress_pct = 100.0
        scan.ai_status = "SKIPPED" if scan.ai_status in ("PENDING", "RUNNING") else scan.ai_status
        scan.completed_at = now
        scan.last_heartbeat_at = now
        scan.error_message = "Scan cancelled by user."
        scan.save(
            update_fields=[
                "status",
                "current_stage",
                "stage_label",
                "progress_pct",
                "ai_status",
                "completed_at",
                "last_heartbeat_at",
                "error_message",
            ]
        )
        return scan

    @staticmethod
    def mark_false_positive(vuln_id: str, user: User):
        """Toggles is_false_positive flag."""
        vuln = Vulnerability.objects.get(id=vuln_id)
        vuln.is_false_positive = not vuln.is_false_positive
        vuln.save()
        return vuln
