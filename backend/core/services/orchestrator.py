"""Scan orchestration and lifecycle service."""

import tempfile
import structlog
import traceback
from datetime import timedelta
from django.utils import timezone
from core.models import Scan, Vulnerability, Repository, AgentLog
from accounts.models import User
from ai.agents.state import WorkflowState
from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)

STALE_IN_PROGRESS_MINUTES = 6
STALE_QUEUED_MINUTES = 3


def trigger_scan(repo: Repository, user: User, branch: str = None, commit: str = None) -> Scan:
    """Creates a Scan record (preventing duplicates) and dispatches the Celery task safely."""
    from core.tasks import execute_langgraph_scan

    # Recover any stale scans on this repo before checking for duplicates
    active_qs = Scan.objects.filter(repository=repo, status__in=['QUEUED', 'IN_PROGRESS'])
    ScanOrchestrationService.recover_stale_scans(active_qs)

    target_branch = branch or repo.default_branch
    existing_active = Scan.objects.filter(
        repository=repo,
        status__in=['QUEUED', 'IN_PROGRESS'],
    ).filter(branch_name__in=[branch, target_branch] if branch is None else [branch]).first()
    if existing_active:
        logger.info("trigger_scan.duplicate_prevented", scan_id=str(existing_active.id), repo_id=str(repo.id))
        return existing_active

    scan = Scan.objects.create(
        repository=repo,
        triggered_by=user,
        trigger_source='MANUAL',
        branch_name=branch,
        commit_hash=commit,
        status='QUEUED'
    )

    try:
        task_result = execute_langgraph_scan.apply_async(args=[str(scan.id)])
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
        scan.status = 'FAILED'
        scan.completed_at = timezone.now()
        scan.error_message = f"Unable to dispatch scan to background worker: {safe_err[:250]}"
        scan.save(update_fields=['status', 'completed_at', 'error_message'])

    return scan


class ScanOrchestrationService:
    def __init__(self, vcs_provider, notifier, file_scanner, ai_orchestrator):
        self.vcs = vcs_provider
        self.notifier = notifier
        self.file_scanner = file_scanner
        self.ai = ai_orchestrator

    @staticmethod
    def recover_stale_scan(scan: Scan) -> Scan:
        """Marks an orphaned QUEUED or IN_PROGRESS scan as FAILED if its timeout window elapsed."""
        now = timezone.now()
        stale_reason = None
        if scan.status == 'IN_PROGRESS':
            ref_time = scan.started_at or scan.created_at
            if ref_time and (now - ref_time) > timedelta(minutes=STALE_IN_PROGRESS_MINUTES):
                stale_reason = "AI Analysis timed out or background worker restarted during execution."
        elif scan.status == 'QUEUED':
            if scan.created_at and (now - scan.created_at) > timedelta(minutes=STALE_QUEUED_MINUTES):
                stale_reason = "Scan remained queued too long; background Celery worker may be unavailable."

        if stale_reason:
            scan.status = 'FAILED'
            scan.completed_at = now
            scan.error_message = stale_reason
            scan.save(update_fields=['status', 'completed_at', 'error_message'])
            logger.warning("scan.stale_recovered", scan_id=str(scan.id), reason=stale_reason)
        return scan

    @classmethod
    def recover_stale_scans(cls, queryset) -> None:
        """Recovers any stale QUEUED/IN_PROGRESS scans in the given queryset."""
        for scan in queryset.filter(status__in=['QUEUED', 'IN_PROGRESS']):
            cls.recover_stale_scan(scan)

    def execute_scan(self, scan_id: str):
        """Loads repo file tree, builds WorkflowState, calls ScanOrchestrator, and updates DB."""
        scan = Scan.objects.get(id=scan_id)
        scan.status = 'IN_PROGRESS'
        scan.started_at = timezone.now()
        scan.error_message = None
        scan.save(update_fields=['status', 'started_at', 'error_message'])

        temp_dir_obj = None
        try:
            self.notifier.publish_progress(scan_id, "Cloning Repository", 5)
            repo_url = scan.repository.clone_url or "local://stub"
            branch = scan.branch_name or scan.repository.default_branch

            temp_dir_obj = tempfile.TemporaryDirectory()
            local_repo_path = temp_dir_obj.name

            self.vcs.clone(repo_url, local_repo_path, branch)

            self.notifier.publish_progress(scan_id, "Analyzing File Tree", 10)
            file_tree = self.file_scanner.generate_file_tree(local_repo_path)

            state = WorkflowState(
                repository_id=scan.repository.id,
                scan_id=str(scan.id),
                repository_url=repo_url,
                local_repo_path=local_repo_path,
                branch=branch,
                file_tree=file_tree
            )

            self.notifier.publish_progress(scan_id, "Building Workflow Plan", 20)
            self.notifier.publish_progress(scan_id, "AI Analysis", 30)
            final_state = self.ai.run_scan(state)

            if final_state.errors:
                fatal_errs = [e for e in final_state.errors if e.error_code in ("MISSING_API_KEY", "INVALID_API_KEY")]
                first_err = fatal_errs[0] if fatal_errs else final_state.errors[0]
                safe_msg = redact_secrets(first_err.message)
                retained_count = len(final_state.findings)
                retained_note = f" Retained {retained_count} deterministic finding(s)." if retained_count > 0 else ""
                scan.status = 'FAILED'
                scan.error_message = f"AI Analysis Failed ({first_err.error_code}): {safe_msg}{retained_note}"
            else:
                scan.status = 'COMPLETED'

        except Exception as e:
            safe_err = redact_secrets(str(e))
            logger.error("execute_scan.failed", scan_id=str(scan_id), error=safe_err, traceback=redact_secrets(traceback.format_exc()))
            scan.status = 'FAILED'
            scan.error_message = f"Analysis Failed: {safe_err}"

        finally:
            try:
                self.notifier.publish_progress(scan_id, "Cleaning Up", 95)
            except Exception:
                pass
            if temp_dir_obj is not None:
                try:
                    temp_dir_obj.cleanup()
                except Exception as cleanup_exc:
                    logger.warning("execute_scan.cleanup_failed", scan_id=str(scan_id), error=redact_secrets(str(cleanup_exc)))

            final_status = scan.status
            final_error = redact_secrets(scan.error_message) if scan.error_message else None

            scan.refresh_from_db()

            scan.status = final_status
            scan.error_message = final_error
            scan.completed_at = timezone.now()

            scan.save(update_fields=['completed_at', 'status', 'error_message'])

    @staticmethod
    def mark_false_positive(vuln_id: str, user: User):
        """Toggles is_false_positive flag."""
        vuln = Vulnerability.objects.get(id=vuln_id)
        vuln.is_false_positive = not vuln.is_false_positive
        vuln.save()
        return vuln
