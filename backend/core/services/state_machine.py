"""Scan lifecycle state machine, progress weights, and structured observability."""

import time
from datetime import timedelta
from typing import Any, Optional

import structlog
from django.db import transaction
from django.utils import timezone

from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)

ACTIVE_STATUSES = {"QUEUED", "IN_PROGRESS"}
TERMINAL_STATUSES = {"COMPLETED", "PARTIAL_SUCCESS", "FAILED", "CANCELLED", "ARCHIVED"}
TERMINAL_STAGES = {"COMPLETED", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}

STAGE_ORDER = [
    "QUEUED",
    "CLONING",
    "ANALYZING",
    "STATIC_SCANNING",
    "FINDINGS_AGGREGATION",
    "WORKFLOW_PLANNING",
    "AI_ANALYSIS",
    "FINALIZING",
]

STAGE_LABELS = {
    "QUEUED": "Queued",
    "CLONING": "Cloning Repository",
    "ANALYZING": "Analyzing File Tree",
    "STATIC_SCANNING": "Static Security Scanning",
    "FINDINGS_AGGREGATION": "Findings Aggregation",
    "WORKFLOW_PLANNING": "Building Workflow Plan",
    "AI_ANALYSIS": "AI Analysis",
    "FINALIZING": "Cleaning Up",
    "COMPLETED": "Completed",
    "PARTIAL_SUCCESS": "Completed (Partial AI)",
    "FAILED": "Failed",
    "CANCELLED": "Cancelled",
}

STAGE_BASE_PROGRESS = {
    "QUEUED": 0.0,
    "CLONING": 5.0,
    "ANALYZING": 15.0,
    "STATIC_SCANNING": 30.0,
    "FINDINGS_AGGREGATION": 60.0,
    "WORKFLOW_PLANNING": 65.0,
    "AI_ANALYSIS": 65.0,
    "FINALIZING": 98.0,
    "COMPLETED": 100.0,
    "PARTIAL_SUCCESS": 100.0,
    "FAILED": 100.0,
    "CANCELLED": 100.0,
}

ALLOWED_STAGE_TRANSITIONS: dict[str, set[str]] = {
    "QUEUED": {"CLONING", "FINALIZING", "FAILED", "CANCELLED"},
    "CLONING": {"ANALYZING", "FINALIZING", "FAILED", "CANCELLED"},
    "ANALYZING": {"STATIC_SCANNING", "FINALIZING", "FAILED", "CANCELLED"},
    "STATIC_SCANNING": {"FINDINGS_AGGREGATION", "FINALIZING", "FAILED", "CANCELLED"},
    "FINDINGS_AGGREGATION": {"WORKFLOW_PLANNING", "FINALIZING", "FAILED", "CANCELLED"},
    "WORKFLOW_PLANNING": {"AI_ANALYSIS", "FINALIZING", "FAILED", "CANCELLED"},
    "AI_ANALYSIS": {"FINALIZING", "FAILED", "CANCELLED"},
    "FINALIZING": {"COMPLETED", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"},
    "COMPLETED": set(),
    "PARTIAL_SUCCESS": set(),
    "FAILED": set(),
    "CANCELLED": set(),
}


def compute_progress_pct(
    stage: str,
    processed_files: int = 0,
    total_files: int = 0,
    sub_fraction: Optional[float] = None,
) -> float:
    """Compute monotonic stage-weighted progress percentage (0.0 to 100.0)."""
    if stage in TERMINAL_STAGES:
        return 100.0
    if stage == "FINALIZING":
        return 98.0
    if stage == "AI_ANALYSIS":
        if total_files > 0:
            ratio = max(0.0, min(1.0, processed_files / float(total_files)))
        elif sub_fraction is not None:
            ratio = max(0.0, min(1.0, sub_fraction))
        else:
            ratio = 0.0
        # 65% -> 95% across bounded AI batches
        return round(65.0 + (ratio * 30.0), 1)
    if stage == "STATIC_SCANNING":
        if total_files > 0:
            ratio = max(0.0, min(1.0, processed_files / float(total_files)))
        elif sub_fraction is not None:
            ratio = max(0.0, min(1.0, sub_fraction))
        else:
            ratio = 0.0
        return round(30.0 + (ratio * 25.0), 1)
    return float(STAGE_BASE_PROGRESS.get(stage, 0.0))


def emit_lifecycle_event(
    *,
    scan_id: str,
    event: str,
    stage: str,
    status: str,
    task_id: Optional[str] = None,
    duration_ms: int = 0,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    retry_count: int = 0,
    level: str = "info",
    **extra: Any,
) -> None:
    """Emit structured, secret-safe scan lifecycle log entry."""
    safe_extra = {
        k: redact_secrets(v) if isinstance(v, str) else v
        for k, v in extra.items()
    }
    log_fn = getattr(logger, level, logger.info)
    log_fn(
        event,
        scan_id=str(scan_id),
        task_id=task_id,
        stage=stage,
        duration_ms=duration_ms,
        status=status,
        provider=provider,
        model=model,
        retry_count=retry_count,
        **safe_extra,
    )


def get_historical_avg_duration_seconds(repository_id: Any, organization_id: Any = None) -> Optional[float]:
    """Compute average completed scan duration from persisted timestamps (returns None if unavailable)."""
    from core.models import Scan

    qs = Scan.objects.filter(
        repository_id=repository_id,
        status__in=["COMPLETED", "PARTIAL_SUCCESS"],
        started_at__isnull=False,
        completed_at__isnull=False,
    ).order_by("-completed_at")[:10]

    durations = [
        (s.completed_at - s.started_at).total_seconds()
        for s in qs
        if s.completed_at and s.started_at and s.completed_at > s.started_at
    ]
    if not durations and organization_id:
        qs_org = Scan.objects.filter(
            repository__organization_id=organization_id,
            status__in=["COMPLETED", "PARTIAL_SUCCESS"],
            started_at__isnull=False,
            completed_at__isnull=False,
        ).order_by("-completed_at")[:10]
        durations = [
            (s.completed_at - s.started_at).total_seconds()
            for s in qs_org
            if s.completed_at and s.started_at and s.completed_at > s.started_at
        ]

    if not durations:
        return None
    return round(sum(durations) / len(durations), 1)


class ScanLifecycleManager:
    """Thread-safe, idempotent scan state manager backed by short PostgreSQL transactions."""

    def __init__(self, scan_id: str, notifier: Any = None, task_id: Optional[str] = None):
        self.scan_id = str(scan_id)
        self.notifier = notifier
        self.task_id = task_id
        self._stage_start_monotonic: dict[str, float] = {}

    def is_cancelled(self) -> bool:
        from core.models import Scan

        status_val = Scan.objects.filter(id=self.scan_id).values_list("status", flat=True).first()
        return status_val == "CANCELLED"

    def transition(
        self,
        new_stage: str,
        *,
        stage_label: Optional[str] = None,
        new_status: Optional[str] = None,
        progress_pct: Optional[float] = None,
        processed_files: Optional[int] = None,
        total_files: Optional[int] = None,
        ai_status: Optional[str] = None,
        ai_provider: Optional[str] = None,
        ai_model: Optional[str] = None,
        ai_error: Optional[str] = None,
        error_message: Optional[str] = None,
        metadata_patch: Optional[dict[str, Any]] = None,
        publish_ws: bool = True,
    ) -> dict[str, Any]:
        """Atomically persist a validated, idempotent state transition without holding locks across I/O."""
        from core.models import Scan

        now = timezone.now()
        now_iso = now.isoformat()
        resolved_label = stage_label or STAGE_LABELS.get(new_stage, new_stage)

        with transaction.atomic():
            scan = Scan.objects.select_for_update().get(id=self.scan_id)

            # Never revert a completed/partial/failed/cancelled scan unless finalizing a cancellation
            if scan.status in TERMINAL_STATUSES and new_stage not in TERMINAL_STAGES:
                return {
                    "transitioned": False,
                    "status": scan.status,
                    "current_stage": scan.current_stage,
                    "progress_pct": scan.progress_pct,
                }

            current_stage = scan.current_stage or "QUEUED"
            if current_stage != new_stage:
                allowed = ALLOWED_STAGE_TRANSITIONS.get(current_stage, set())
                # Allow direct terminal fallback from any active stage if error recovery requires it
                if new_stage not in allowed and new_stage not in {"FINALIZING", "FAILED", "CANCELLED", "PARTIAL_SUCCESS"}:
                    logger.warning(
                        "scan.invalid_stage_transition_ignored",
                        scan_id=self.scan_id,
                        from_stage=current_stage,
                        to_stage=new_stage,
                    )
                    return {
                        "transitioned": False,
                        "status": scan.status,
                        "current_stage": current_stage,
                        "progress_pct": scan.progress_pct,
                    }

            timestamps = dict(scan.stage_timestamps or {})
            if current_stage != new_stage and current_stage in timestamps:
                prev_entry = dict(timestamps[current_stage])
                if not prev_entry.get("completed_at"):
                    prev_entry["completed_at"] = now_iso
                    mono_start = self._stage_start_monotonic.pop(current_stage, None)
                    if mono_start is not None:
                        prev_entry["duration_ms"] = round((time.monotonic() - mono_start) * 1000)
                    prev_entry.setdefault("status", "COMPLETED")
                timestamps[current_stage] = prev_entry

            if new_stage not in timestamps:
                self._stage_start_monotonic[new_stage] = time.monotonic()
                timestamps[new_stage] = {
                    "label": resolved_label,
                    "started_at": now_iso,
                    "status": "COMPLETED" if new_stage in TERMINAL_STAGES else "IN_PROGRESS",
                }
            elif new_stage in TERMINAL_STAGES:
                entry = dict(timestamps[new_stage])
                entry["completed_at"] = now_iso
                entry["status"] = new_stage
                timestamps[new_stage] = entry

            scan.current_stage = new_stage
            scan.stage_label = resolved_label
            scan.stage_timestamps = timestamps
            scan.last_heartbeat_at = now

            if self.task_id and not scan.task_id:
                scan.task_id = self.task_id

            if new_status is not None:
                scan.status = new_status
                if new_status == "IN_PROGRESS" and not scan.started_at:
                    scan.started_at = now
                if new_status in TERMINAL_STATUSES:
                    scan.completed_at = scan.completed_at or now

            if processed_files is not None:
                scan.processed_files = processed_files
            if total_files is not None:
                scan.total_files = total_files

            computed_pct = (
                progress_pct
                if progress_pct is not None
                else compute_progress_pct(new_stage, scan.processed_files, scan.total_files)
            )
            # Keep progress monotonic inside active stages
            if new_stage in TERMINAL_STAGES:
                scan.progress_pct = 100.0
            else:
                scan.progress_pct = max(float(scan.progress_pct or 0.0), float(computed_pct))

            if ai_status is not None:
                scan.ai_status = ai_status
            if ai_provider is not None:
                scan.ai_provider = ai_provider
            if ai_model is not None:
                scan.ai_model = ai_model
            if ai_error is not None:
                scan.ai_error = redact_secrets(ai_error)
            if error_message is not None:
                scan.error_message = redact_secrets(error_message)

            if metadata_patch:
                merged_meta = dict(scan.analysis_metadata or {})
                merged_meta.update(metadata_patch)
                scan.analysis_metadata = merged_meta

            scan.save(
                update_fields=[
                    "status",
                    "current_stage",
                    "stage_label",
                    "progress_pct",
                    "processed_files",
                    "total_files",
                    "ai_status",
                    "ai_provider",
                    "ai_model",
                    "ai_error",
                    "task_id",
                    "stage_timestamps",
                    "analysis_metadata",
                    "last_heartbeat_at",
                    "started_at",
                    "completed_at",
                    "error_message",
                    "updated_at",
                ]
            )
            snapshot = {
                "transitioned": True,
                "status": scan.status,
                "current_stage": scan.current_stage,
                "stage_label": scan.stage_label,
                "progress_pct": scan.progress_pct,
                "processed_files": scan.processed_files,
                "total_files": scan.total_files,
                "ai_status": scan.ai_status,
                "error_message": scan.error_message,
            }

        if publish_ws and self.notifier:
            ws_details = {
                "status": snapshot["status"],
                "current_stage": snapshot["current_stage"],
                "stage_label": snapshot["stage_label"],
                "ai_status": snapshot["ai_status"],
                "progress": {
                    "processed_files": snapshot["processed_files"],
                    "total_files": snapshot["total_files"],
                },
            }
            if snapshot["error_message"]:
                ws_details["error_message"] = snapshot["error_message"]
            self.notifier.publish_progress(
                self.scan_id,
                resolved_label,
                int(round(snapshot["progress_pct"])),
                details=ws_details,
            )

        return snapshot

    def update_ai_heartbeat(
        self,
        *,
        processed_files: int,
        total_files: int,
        current_file: Optional[str] = None,
        ai_provider: Optional[str] = None,
        ai_model: Optional[str] = None,
    ) -> None:
        """Persist batched AI progress and heartbeat in PostgreSQL so HTTP polling mirrors WS truth."""
        from core.models import Scan

        pct = compute_progress_pct("AI_ANALYSIS", processed_files, total_files)
        update_kwargs: dict[str, Any] = {
            "processed_files": processed_files,
            "total_files": total_files,
            "progress_pct": pct,
            "last_heartbeat_at": timezone.now(),
            "updated_at": timezone.now(),
        }
        if ai_provider:
            update_kwargs["ai_provider"] = ai_provider
        if ai_model:
            update_kwargs["ai_model"] = ai_model

        Scan.objects.filter(
            id=self.scan_id,
            status="IN_PROGRESS",
            current_stage="AI_ANALYSIS",
        ).update(**update_kwargs)

    def update_static_heartbeat(
        self,
        *,
        processed_files: int,
        total_files: int,
        current_file: Optional[str] = None,
    ) -> None:
        """Persist per-file static scan progress, active file, and heartbeat timestamp."""
        from core.models import Scan

        pct = compute_progress_pct("STATIC_SCANNING", processed_files, total_files)
        with transaction.atomic():
            scan = Scan.objects.select_for_update().filter(id=self.scan_id).first()
            if not scan or scan.status != "IN_PROGRESS" or scan.current_stage != "STATIC_SCANNING":
                return
            meta = dict(scan.analysis_metadata or {})
            meta["current_file"] = current_file
            scan.processed_files = processed_files
            if total_files > 0:
                scan.total_files = total_files
            scan.progress_pct = max(float(scan.progress_pct or 0.0), pct)
            scan.last_heartbeat_at = timezone.now()
            scan.analysis_metadata = meta
            scan.save(
                update_fields=[
                    "processed_files",
                    "total_files",
                    "progress_pct",
                    "last_heartbeat_at",
                    "analysis_metadata",
                    "updated_at",
                ]
            )

        if self.notifier and current_file:
            self.notifier.publish_progress(
                self.scan_id,
                "Static Security Scanning",
                int(round(pct)),
                details={
                    "type": "progress",
                    "file": current_file,
                    "scanner": "Static Security Scanning",
                    "current_stage": "STATIC_SCANNING",
                    "stage": "Static Security Scanning",
                    "progress": {
                        "processed_files": processed_files,
                        "total_files": total_files,
                    },
                },
            )
