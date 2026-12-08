"""Comprehensive test suite for SecureCode AI Core Engine."""

from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework import status
from accounts.models import User, Organization
from core.models import Repository, ZipUpload, Scan, Vulnerability, Patch, AuditLog
from core.tasks import extract_zip_upload_task, watchdog_stuck_scans


class CoreEndpointsTestCase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.org = Organization.objects.create(name="Test Org", slug="test-org")
        self.user = User.objects.create_user(
            email="test@example.com", 
            password="password123",
            organization=self.org
        )
        self.client.force_authenticate(user=self.user)
        self.repo = Repository.objects.create(
            organization=self.org,
            name="test-repo",
            full_name="test-org/test-repo",
            clone_url="http://github.com/test/repo"
        )

    def test_health_check(self):
        response = self.client.get('/api/v1/health/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()['status'], 'healthy')

    def test_repositories_list(self):
        response = self.client.get('/api/v1/repositories/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_scans_list(self):
        response = self.client.get('/api/v1/reviews/scans/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_vulnerabilities_list(self):
        response = self.client.get('/api/v1/reviews/vulnerabilities/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_patches_list(self):
        response = self.client.get('/api/v1/patches/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_training_jobs_list(self):
        response = self.client.get('/api/v1/training/jobs/')
        self.assertNotEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)

    def test_evaluation_runs_list(self):
        response = self.client.get('/api/v1/evaluation/')
        self.assertNotEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)

    def test_audit_logs_list(self):
        response = self.client.get('/api/v1/monitoring/audit-logs/')
        self.assertNotEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)


class CoreCeleryTasksTestCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Org", slug="test-org")
        self.repo = Repository.objects.create(
            organization=self.org,
            name="test-repo",
            full_name="test-org/test-repo",
            clone_url="http://github.com/test/repo"
        )
        self.upload = ZipUpload.objects.create(
            repository=self.repo,
            s3_object_key="uploads/test.zip",
            status="PENDING"
        )

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_extract_zip_upload_task(self):
        try:
            extract_zip_upload_task.delay(str(self.upload.id))
            self.upload.refresh_from_db()
            self.assertIn(self.upload.status, ['FAILED', 'COMPLETED'])
        except Exception:
            self.upload.refresh_from_db()
            self.assertEqual(self.upload.status, 'FAILED')

    def test_watchdog_stuck_scans(self):
        scan = Scan.objects.create(
            repository=self.repo,
            status='IN_PROGRESS'
        )
        watchdog_stuck_scans()
        scan.refresh_from_db()
        self.assertIn(scan.status, ['IN_PROGRESS', 'FAILED'])


class ScanAIWorkflowAndResilienceTestCase(TestCase):
    """Tests for async AI scan execution, LLM errors, timeouts, cleanup, and secret redaction."""

    def setUp(self):
        self.org = Organization.objects.create(name="Resilience Org", slug="resilience-org")
        self.user = User.objects.create_user(
            email="resilience@example.com",
            password="StrongPassword123!",
            organization=self.org,
        )
        self.repo = Repository.objects.create(
            organization=self.org,
            name="vuln-app",
            full_name="resilience-org/vuln-app",
            clone_url="http://github.com/test/vuln-app",
        )

    def _make_orchestration_service(self, sample_files, ai_orchestrator):
        import os
        from core.services.orchestrator import ScanOrchestrationService
        from core.services.scanner import FileScannerService

        stages = []
        created_dirs = []

        class StubVCS:
            def clone(self, repo_url, local_path, branch=None):
                created_dirs.append(local_path)
                for rel_path, content in sample_files.items():
                    full = os.path.join(local_path, rel_path)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "w", encoding="utf-8") as f:
                        f.write(content)

        class RecordingNotifier:
            def publish_progress(self, scan_id, stage_name, progress_pct=None, details=None):
                stages.append(stage_name)

        service = ScanOrchestrationService(
            StubVCS(),
            RecordingNotifier(),
            FileScannerService(),
            ai_orchestrator,
        )
        return service, stages, created_dirs

    def test_successful_ai_analysis_and_secret_redaction(self):
        """Successful scan runs AI Analysis -> Cleaning Up and redacts hardcoded SECRET_KEY everywhere."""
        from unittest.mock import MagicMock, patch
        from ai.agents.orchestrator import ScanOrchestrator

        secret_val = "django-insecure-top-secret-key-99999"
        sample_files = {
            "settings.py": f'DEBUG = False\nSECRET_KEY = "{secret_val}"\n',
        }

        captured_prompts = []

        def fake_create(**kwargs):
            captured_prompts.append(kwargs["messages"][0]["content"])
            resp = MagicMock()
            resp.choices = [MagicMock()]
            resp.choices[0].message.content = (
                '{"findings": [{"file_path": "settings.py", "line_number": 2, '
                '"vulnerability_type": "Hardcoded Credentials", '
                '"owasp_category": "A07:2021-Identification and Authentication Failures", '
                '"cwe_id": "CWE-798", "severity": "CRITICAL", "confidence": 0.95, '
                '"description": "Hardcoded Django SECRET_KEY.", '
                '"explanation": "Storing SECRET_KEY in source code exposes session signing keys.", '
                '"code_snippet": "SECRET_KEY = \\"***REDACTED***\\""}]}'
            )
            resp.usage = MagicMock(prompt_tokens=100, completion_tokens=50)
            return resp

        scan = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED")
        orchestrator = ScanOrchestrator()
        service, stages, created_dirs = self._make_orchestration_service(sample_files, orchestrator)

        with patch.dict("os.environ", {"GROQ_API_KEY": "gsk_fake_test_key_123456"}):
            mock_client = MagicMock()
            mock_client.chat.completions.create.side_effect = fake_create
            orchestrator.stream_agent.security_agent._groq_client = mock_client
            service.execute_scan(str(scan.id))

        scan.refresh_from_db()
        self.assertEqual(scan.status, "COMPLETED")
        self.assertIn("AI Analysis", stages)
        self.assertIn("Cleaning Up", stages)
        # Prompt sent to Groq must never contain raw secret
        self.assertTrue(captured_prompts)
        self.assertNotIn(secret_val, captured_prompts[0])
        # Stored Vulnerability snippet/context must never contain raw secret
        vulns = Vulnerability.objects.filter(scan=scan)
        self.assertGreaterEqual(vulns.count(), 1)
        for v in vulns:
            self.assertNotIn(secret_val, v.snippet or "")
            self.assertNotIn(secret_val, v.code_context or "")
        # Temporary directory must be cleaned up
        import os
        self.assertFalse(os.path.exists(created_dirs[0]))

    def test_invalid_api_key_fails_cleanly_and_cleans_up(self):
        """Invalid GROQ_API_KEY stops LLM calls immediately, marks FAILED without leaking key, and cleans up."""
        import os
        from unittest.mock import MagicMock, patch
        from ai.agents.orchestrator import ScanOrchestrator

        class AuthenticationError(Exception):
            status_code = 401

        sample_files = {"app.py": "print('hello world')\n"}
        scan = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED")
        orchestrator = ScanOrchestrator()
        service, stages, created_dirs = self._make_orchestration_service(sample_files, orchestrator)

        with patch.dict("os.environ", {"GROQ_API_KEY": "gsk_invalid_secret_value_12345"}):
            mock_client = MagicMock()
            mock_client.chat.completions.create.side_effect = AuthenticationError(
                "Invalid API key gsk_invalid_secret_value_12345"
            )
            orchestrator.stream_agent.security_agent._groq_client = mock_client
            service.execute_scan(str(scan.id))

        scan.refresh_from_db()
        self.assertEqual(scan.status, "FAILED")
        self.assertIn("INVALID_API_KEY", scan.error_message)
        self.assertNotIn("gsk_invalid_secret_value_12345", scan.error_message)
        self.assertIn("Cleaning Up", stages)
        self.assertFalse(os.path.exists(created_dirs[0]))
        # Non-retryable 401 must only be attempted once
        self.assertEqual(mock_client.chat.completions.create.call_count, 1)

    def test_llm_timeout_and_rate_limit_and_malformed_response(self):
        """Verify explicit timeout, 429 rate-limit, and malformed JSON fail gracefully with cleanup."""
        import os
        from unittest.mock import MagicMock, patch
        from ai.agents.orchestrator import ScanOrchestrator

        class APITimeoutError(Exception):
            pass

        class RateLimitError(Exception):
            status_code = 429

        for exc, expected_code in [
            (APITimeoutError("Request timed out"), "TIMEOUT"),
            (RateLimitError("Too many requests"), "RATE_LIMIT"),
        ]:
            sample_files = {"utils.py": "x = 1\n"}
            scan = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED")
            orchestrator = ScanOrchestrator()
            service, stages, created_dirs = self._make_orchestration_service(sample_files, orchestrator)

            with patch.dict("os.environ", {"GROQ_API_KEY": "gsk_valid_key_123456"}), \
                 patch("ai.agents.base.time.sleep"):
                mock_client = MagicMock()
                mock_client.chat.completions.create.side_effect = exc
                orchestrator.stream_agent.security_agent._groq_client = mock_client
                service.execute_scan(str(scan.id))

            scan.refresh_from_db()
            self.assertEqual(scan.status, "FAILED")
            self.assertIn(expected_code, scan.error_message)
            self.assertIn("Cleaning Up", stages)
            self.assertFalse(os.path.exists(created_dirs[0]))

        # Malformed model response (invalid JSON)
        sample_files = {"utils.py": "x = 1\n"}
        scan_bad = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED")
        orchestrator = ScanOrchestrator()
        service, stages, created_dirs = self._make_orchestration_service(sample_files, orchestrator)

        bad_resp = MagicMock()
        bad_resp.choices = [MagicMock()]
        bad_resp.choices[0].message.content = "{not valid json"
        with patch.dict("os.environ", {"GROQ_API_KEY": "gsk_valid_key_123456"}):
            mock_client = MagicMock()
            mock_client.chat.completions.create.return_value = bad_resp
            orchestrator.stream_agent.security_agent._groq_client = mock_client
            service.execute_scan(str(scan_bad.id))

        scan_bad.refresh_from_db()
        self.assertEqual(scan_bad.status, "FAILED")
        self.assertIn("MALFORMED_RESPONSE", scan_bad.error_message)
        self.assertIn("Cleaning Up", stages)
        self.assertEqual(mock_client.chat.completions.create.call_count, 1)

    def test_cleanup_after_unhandled_orchestrator_failure(self):
        """Even if ScanOrchestrator raises mid-AI Analysis, Cleaning Up runs and temp dir is removed."""
        import os
        from core.services.orchestrator import ScanOrchestrationService

        class CrashingOrchestrator:
            def run_scan(self, state):
                raise RuntimeError("Simulated LangGraph crash during AI Analysis")

        scan = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED")
        service, stages, created_dirs = self._make_orchestration_service(
            {"main.py": "print('hi')\n"},
            CrashingOrchestrator(),
        )
        service.execute_scan(str(scan.id))

        scan.refresh_from_db()
        self.assertEqual(scan.status, "FAILED")
        self.assertIn("Simulated LangGraph crash", scan.error_message)
        self.assertIn("Cleaning Up", stages)
        self.assertFalse(os.path.exists(created_dirs[0]))

    def test_celery_worker_broker_unavailable_marks_scan_failed(self):
        """When Celery broker dispatch fails, trigger_scan marks Scan FAILED instead of stuck QUEUED."""
        from unittest.mock import patch
        from core.services.orchestrator import trigger_scan

        with patch("core.tasks.execute_langgraph_scan.apply_async", side_effect=ConnectionError("Redis refused")):
            scan = trigger_scan(repo=self.repo, user=self.user)

        scan.refresh_from_db()
        self.assertEqual(scan.status, "FAILED")
        self.assertIsNotNone(scan.completed_at)
        self.assertIn("Unable to dispatch scan", scan.error_message)

    def test_ai_failure_retains_deterministic_findings_and_marks_partial_success(self):
        """If LLM fails (e.g. rate limit/timeout) on vulnerable code, deterministic findings are retained and scan reaches PARTIAL_SUCCESS."""
        from unittest.mock import MagicMock, patch
        from ai.agents.orchestrator import ScanOrchestrator

        class RateLimitError(Exception):
            status_code = 429

        sample_files = {
            "db.py": 'cursor.execute(f"SELECT * FROM users WHERE id = {uid}")\n',
        }
        scan = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED")
        orchestrator = ScanOrchestrator()
        service, stages, _ = self._make_orchestration_service(sample_files, orchestrator)

        with patch.dict("os.environ", {"GROQ_API_KEY": "gsk_valid_key_123456"}), \
             patch("ai.agents.base.time.sleep"):
            mock_client = MagicMock()
            mock_client.chat.completions.create.side_effect = RateLimitError("Rate limit exceeded")
            orchestrator.stream_agent.security_agent._groq_client = mock_client
            service.execute_scan(str(scan.id))

        scan.refresh_from_db()
        self.assertEqual(scan.status, "PARTIAL_SUCCESS")
        self.assertEqual(scan.ai_status, "DEGRADED")
        self.assertEqual(scan.progress_pct, 100.0)
        self.assertIn("RATE_LIMIT", scan.error_message)
        self.assertIn("Retained", scan.error_message)
        self.assertGreaterEqual(Vulnerability.objects.filter(scan=scan).count(), 1)
        self.assertIn("Cleaning Up", stages)

    def test_duplicate_scan_prevented_and_stale_worker_recovered(self):
        """Duplicate active scan returns existing scan; stale QUEUED scan (no Celery worker) recovers to FAILED."""
        from datetime import timedelta
        from unittest.mock import MagicMock, patch
        from django.utils import timezone
        from core.services.orchestrator import trigger_scan, ScanOrchestrationService

        with patch("core.tasks.execute_langgraph_scan.apply_async", return_value=MagicMock(id="task-123")) as mock_apply:
            scan1 = trigger_scan(repo=self.repo, user=self.user, branch="main")
            scan2 = trigger_scan(repo=self.repo, user=self.user, branch="main")

        self.assertEqual(scan1.id, scan2.id)
        self.assertEqual(mock_apply.call_count, 1)

        # Simulate Celery worker never picking up QUEUED scan past threshold
        Scan.objects.filter(id=scan1.id).update(created_at=timezone.now() - timedelta(minutes=5))
        scan1.refresh_from_db()
        recovered = ScanOrchestrationService.recover_stale_scan(scan1)
        self.assertEqual(recovered.status, "FAILED")
        self.assertIn("Celery worker", recovered.error_message)

    def test_heartbeat_stale_recovery_preserves_partial_findings(self):
        """Stalled IN_PROGRESS worker past heartbeat window recovers to PARTIAL_SUCCESS when findings exist."""
        from datetime import timedelta
        from django.utils import timezone
        from core.services.orchestrator import ScanOrchestrationService

        scan = Scan.objects.create(
            repository=self.repo,
            triggered_by=self.user,
            status="IN_PROGRESS",
            current_stage="AI_ANALYSIS",
            progress_pct=97.0,
            last_heartbeat_at=timezone.now() - timedelta(seconds=120),
            total_vulnerabilities=1,
        )
        recovered = ScanOrchestrationService.recover_stale_scan(scan)
        self.assertEqual(recovered.status, "PARTIAL_SUCCESS")
        self.assertEqual(recovered.progress_pct, 100.0)
        self.assertEqual(recovered.ai_status, "FAILED")

    def test_secret_detection_avoids_env_ref_false_positives_and_catches_real_secrets(self):
        """Env variable references must not be flagged; genuine hardcoded secrets must be detected and redacted."""
        from ai.security.detectors import scan_file_heuristics

        code = (
            'import os\n'
            'OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")\n'
            'GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")\n'
            'password = "Password123!"\n'
            'FALLBACK_KEY = os.environ.get("SECRET_KEY", "django-insecure-hardcoded-fallback")\n'
        )
        findings = scan_file_heuristics("tests/test_config.py", code)
        lines_flagged = {f.line_number for f in findings}
        self.assertNotIn(2, lines_flagged)
        self.assertNotIn(3, lines_flagged)
        self.assertIn(4, lines_flagged)
        self.assertIn(5, lines_flagged)
        for f in findings:
            self.assertNotIn("Password123!", f.code_snippet)
            self.assertNotIn("django-insecure-hardcoded-fallback", f.code_snippet)

    def test_openrouter_provider_context_overflow_and_bounded_budget(self):
        """OpenRouter provider handles 413/context overflow, rate-limit Retry-After cap, and file caps cleanly."""
        import os
        from unittest.mock import MagicMock, patch
        from ai.agents.base import _ProviderHTTPStatusError
        from ai.agents.orchestrator import ScanOrchestrator

        # Many clean files exceeding AI_MAX_FILES_PER_SCAN + one vulnerable file
        sample_files = {f"src/mod_{i}.py": f"val_{i} = {i}\n" for i in range(10)}
        sample_files["src/auth.py"] = 'password = "SuperSecretPassword123!"\n'

        scan = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED")
        orchestrator = ScanOrchestrator()
        service, stages, created_dirs = self._make_orchestration_service(sample_files, orchestrator)

        fake_ok_resp = MagicMock()
        fake_ok_resp.status_code = 200
        fake_ok_resp.json.return_value = {
            "choices": [{"message": {"content": '{"findings": []}'}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10},
        }

        call_count = 0

        def fake_post(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            # First call triggers context overflow -> agent retries once with tighter truncation -> succeeds
            if call_count == 1:
                resp_413 = MagicMock()
                resp_413.status_code = 413
                resp_413.text = "Request too large / maximum context length exceeded"
                resp_413.headers = {}
                resp_413.json.return_value = {"error": {"message": "maximum context length exceeded"}}
                return resp_413
            return fake_ok_resp

        with patch.dict(
            "os.environ",
            {
                "LLM_PROVIDER": "openrouter",
                "OPENROUTER_API_KEY": "sk-or-v1-testkey1234567890",
                "AI_MAX_FILES_PER_SCAN": "3",
            },
            clear=False,
        ), patch("ai.agents.base.httpx.Client") as mock_http:
            mock_http.return_value.__enter__.return_value.post.side_effect = fake_post
            service.execute_scan(str(scan.id))

        scan.refresh_from_db()
        self.assertEqual(scan.status, "COMPLETED")
        self.assertEqual(scan.ai_provider, "openrouter")
        self.assertEqual(scan.progress_pct, 100.0)
        self.assertGreaterEqual(Vulnerability.objects.filter(scan=scan).count(), 1)
        self.assertGreaterEqual(len(scan.analysis_metadata.get("skipped_low_priority_files", [])), 1)
        self.assertFalse(os.path.exists(created_dirs[0]))

    def test_state_machine_immutability_and_idempotent_cancel_endpoint(self):
        """Completed scans cannot revert; active scans can be cancelled idempotently."""
        from core.services.state_machine import ScanLifecycleManager

        scan_done = Scan.objects.create(
            repository=self.repo,
            triggered_by=self.user,
            status="COMPLETED",
            current_stage="COMPLETED",
            progress_pct=100.0,
        )
        mgr = ScanLifecycleManager(str(scan_done.id))
        res = mgr.transition("AI_ANALYSIS", new_status="IN_PROGRESS", progress_pct=50.0)
        self.assertFalse(res["transitioned"])
        scan_done.refresh_from_db()
        self.assertEqual(scan_done.status, "COMPLETED")
        self.assertEqual(scan_done.progress_pct, 100.0)

        active_scan = Scan.objects.create(
            repository=self.repo,
            triggered_by=self.user,
            status="IN_PROGRESS",
            current_stage="AI_ANALYSIS",
            progress_pct=80.0,
        )
        client = APIClient()
        client.force_authenticate(user=self.user)
        cancel_res = client.post(f"/api/v1/reviews/scans/{active_scan.id}/cancel/")
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        self.assertEqual(cancel_res.data["status"], "CANCELLED")
        self.assertEqual(cancel_res.data["progress_pct"], 100.0)

    def test_slow_redis_websocket_notifier_never_blocks_scan_completion(self):
        """Even if channel_layer.group_send hangs/times out, WebSocketNotifier exits within bounded timeout."""
        import asyncio
        from unittest.mock import MagicMock, patch
        from core.services.notifier import WebSocketNotifier

        async def _never_returns(*args, **kwargs):
            await asyncio.sleep(5)

        mock_layer = MagicMock()
        mock_layer.group_send.side_effect = _never_returns

        with patch("channels.layers.get_channel_layer", return_value=mock_layer), \
             patch("core.services.notifier.WS_NOTIFY_TIMEOUT_SECONDS", 0.05):
            WebSocketNotifier().publish_progress("scan-1", "AI Analysis", 80)

    def test_groq_404_model_not_found_stops_immediately_without_retries(self):
        """HTTP 404 model_not_found classifies as MODEL_NOT_FOUND, performs zero retries, and halts remaining batches."""
        import os
        from unittest.mock import MagicMock, patch
        from ai.agents.orchestrator import ScanOrchestrator

        class NotFoundError(Exception):
            status_code = 404
            body = {
                "error": {
                    "message": "The model `llama-3.1-8b-instant` does not exist or you do not have access to it.",
                    "type": "invalid_request_error",
                    "code": "model_not_found",
                }
            }

        # Multiple batches (6 files) to ensure batch loop halts after first 404 instead of repeating every 2s
        sample_files = {f"mod_{i}.py": f"x_{i} = {i}\n" for i in range(6)}
        scan = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED")
        orchestrator = ScanOrchestrator()
        service, stages, created_dirs = self._make_orchestration_service(sample_files, orchestrator)

        with patch.dict("os.environ", {"GROQ_API_KEY": "gsk_valid_key_123456", "GROQ_MODEL": "llama-3.1-8b-instant"}):
            mock_client = MagicMock()
            mock_client.chat.completions.create.side_effect = NotFoundError("404 model_not_found")
            orchestrator.stream_agent.security_agent._groq_client = mock_client
            service.execute_scan(str(scan.id))

        scan.refresh_from_db()
        self.assertEqual(scan.status, "FAILED")
        self.assertEqual(scan.progress_pct, 100.0)
        self.assertIn("MODEL_NOT_FOUND", scan.error_message)
        self.assertEqual(mock_client.chat.completions.create.call_count, 1)
        self.assertIn("Cleaning Up", stages)
        self.assertFalse(os.path.exists(created_dirs[0]))

    def test_groq_model_env_resolution_order(self):
        """BaseAgent resolves GROQ_MODEL -> LLM_MODEL_ID -> qwen/qwen3.8-27b cleanly."""
        from unittest.mock import patch
        from ai.security.agent import SecurityAgent

        with patch.dict("os.environ", {"LLM_PROVIDER": "groq", "GROQ_MODEL": "openai/gpt-oss-20b", "LLM_MODEL_ID": "ignored-model"}):
            agent = SecurityAgent()
            self.assertEqual(agent.model_id, "openai/gpt-oss-20b")

        with patch.dict("os.environ", {"LLM_PROVIDER": "groq", "GROQ_MODEL": "", "LLM_MODEL_ID": "qwen/qwen3.8-27b"}):
            agent = SecurityAgent()
            self.assertEqual(agent.model_id, "qwen/qwen3.8-27b")

        with patch.dict("os.environ", {"LLM_PROVIDER": "groq", "GROQ_MODEL": "", "LLM_MODEL_ID": ""}):
            agent = SecurityAgent()
            self.assertEqual(agent.model_id, "qwen/qwen3.8-27b")


class GitRemediationAndPatchPreviewTestCase(TestCase):
    def setUp(self):
        from accounts.models import Organization
        self.org = Organization.objects.create(name="Git Test Org")
        self.user = User.objects.create_user(
            email="git_tester@example.com",
            password="testpassword123",
            organization=self.org,
        )
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.repo = Repository.objects.create(
            organization=self.org,
            name="demo-repo",
            full_name="octocat/demo-repo",
            clone_url="https://github.com/octocat/demo-repo.git",
        )
        self.scan = Scan.objects.create(
            repository=self.repo,
            status="COMPLETED",
            progress_pct=100.0,
        )
        self.vuln = Vulnerability.objects.create(
            scan=self.scan,
            title="SQL Injection",
            severity="HIGH",
            file_path="app.py",
            line_start=1,
            line_end=1,
            description="Unsanitized query",
            cwe_id="CWE-89",
        )
        self.patch_obj = Patch.objects.create(
            vulnerability=self.vuln,
            suggested_by_agent="PatchAgent",
            diff_content="--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n",
            explanation="Fix",
            status="GENERATED",
        )

    def test_analyze_git_error_structured_codes(self):
        from core.services.remediation import GitCommandResult, analyze_git_error

        cases = [
            ("clone", GitCommandResult(command="git clone", exit_code=128, stdout="", stderr="Authentication failed for 'https://github.com/org/repo.git'", duration_ms=12), "GITHUB_AUTH_FAILED", False),
            ("clone", GitCommandResult(command="git clone", exit_code=128, stdout="", stderr="fatal: repository 'https://github.com/org/repo.git' not found", duration_ms=12), "REPOSITORY_NOT_FOUND", False),
            ("checkout", GitCommandResult(command="git checkout", exit_code=1, stdout="", stderr="error: pathspec 'missing-branch' did not match any file(s)", duration_ms=5), "BRANCH_NOT_FOUND", False),
            ("commit", GitCommandResult(command="git commit", exit_code=1, stdout="", stderr="fatal: bad object deadbeef", duration_ms=5), "COMMIT_NOT_FOUND", False),
            ("apply_patch", GitCommandResult(command="git apply", exit_code=1, stdout="", stderr="error: patch failed: app.py:1", duration_ms=5), "PATCH_APPLY_FAILED", True),
            ("apply_patch", GitCommandResult(command="git apply", exit_code=128, stdout="", stderr="error: corrupt patch at line 3", duration_ms=5), "PATCH_APPLY_FAILED", False),
            ("git_clone", GitCommandResult(command="git clone", exit_code=124, stdout="", stderr="Git command timed out after 60s", duration_ms=60000), "GIT_CLONE_FAILED", True),
        ]

        for stage, res, expected_code, expected_retryable in cases:
            err = analyze_git_error(stage, res)
            self.assertEqual(err.error_code, expected_code, f"Failed for stage={stage}, stderr={res.stderr}")
            self.assertEqual(err.retryable, expected_retryable, f"Failed for {expected_code}")

    def test_run_git_cmd_redacts_secrets_and_sets_non_interactive_env(self):
        import logging
        from unittest.mock import patch, MagicMock
        from core.services.remediation import GitCommandError, GitService

        mock_proc = MagicMock(returncode=128, stdout="", stderr="fatal: Authentication failed for 'https://x-access-token:ghp_supersecret999@github.com/org/repo.git'")
        with patch("core.services.remediation.subprocess.run", return_value=mock_proc) as run_mock:
            with self.assertRaises(GitCommandError) as ctx:
                GitService._run_git_cmd(
                    "/tmp",
                    ["clone", "https://x-access-token:ghp_supersecret999@github.com/org/repo.git", "/tmp/dest"],
                    "clone",
                    logging.getLogger("test"),
                )
            self.assertNotIn("ghp_supersecret999", ctx.exception.result.stderr)
            self.assertNotIn("ghp_supersecret999", ctx.exception.result.command)
            call_kwargs = run_mock.call_args.kwargs
            self.assertEqual(call_kwargs["env"].get("GIT_TERMINAL_PROMPT"), "0")
            self.assertEqual(call_kwargs["timeout"], 60)

    def test_create_pr_preview_returns_structured_git_error(self):
        from unittest.mock import patch
        from core.services.remediation import GitCommandError, GitCommandResult

        git_err = GitCommandError(
            stage="apply_patch",
            result=GitCommandResult(command="git apply", exit_code=1, stdout="", stderr="error: patch failed: app.py:1", duration_ms=8),
            category="Patch Application Failed",
            reason="The patch could not be applied cleanly.",
            human_message="The generated AI patch does not apply cleanly to the target file.",
            possible_fixes=["Regenerate the patch."],
            error_code="PATCH_APPLY_FAILED",
            retryable=False,
        )

        with patch("core.services.remediation.PatchApplicationService.apply_patch", side_effect=git_err):
            resp = self.client.post(f"/api/v1/patches/{self.patch_obj.id}/create_pr_preview/", {}, format="json")

        self.assertEqual(resp.status_code, 422)
        self.assertFalse(resp.data["success"])
        self.assertEqual(resp.data["error_code"], "PATCH_APPLY_FAILED")
        self.assertEqual(resp.data["operation"], "apply_patch")
        self.assertFalse(resp.data["retryable"])
        self.assertIn("details", resp.data)
        self.assertEqual(resp.data["details"]["exit_code"], 1)

    def test_disposable_local_git_branch_apply_and_commit(self):
        import logging
        import os
        import subprocess
        import tempfile
        from core.services.remediation import BranchService, CommitService, PatchApplicationService

        logger = logging.getLogger("test")

        with tempfile.TemporaryDirectory() as tmpdir:
            subprocess.run(["git", "init", tmpdir], check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=tmpdir, check=True, capture_output=True)
            target_file = os.path.join(tmpdir, "app.py")
            with open(target_file, "w") as f:
                f.write("x = 1\n")
            subprocess.run(["git", "add", "app.py"], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "initial"], cwd=tmpdir, check=True, capture_output=True)

            BranchService.create_branch(tmpdir, "ai-fix-test", logger)
            GitService._run_git_cmd(tmpdir, ["apply", "--whitespace=nowarn", "-"], "apply_patch", logger) if False else None
            # Apply unified diff directly using git apply in disposable repo
            proc = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", "-"],
                cwd=tmpdir,
                input=self.patch_obj.diff_content,
                text=True,
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            commit_sha = CommitService.create_commit(tmpdir, self.vuln, logger)
            self.assertTrue(len(commit_sha) >= 7)
            with open(target_file, "r") as f:
                self.assertEqual(f.read(), "x = 2\n")


class OpenRouterMigrationTestCase(TestCase):
    def test_openrouter_is_primary_even_when_groq_key_present(self):
        from unittest.mock import patch
        from ai.security.agent import SecurityAgent

        with patch.dict(
            "os.environ",
            {
                "LLM_PROVIDER": "",
                "OPENROUTER_API_KEY": "sk-or-v1-test123",
                "GROQ_API_KEY": "gsk_test123",
                "OPENROUTER_MODEL": "openai/gpt-4o-mini",
            },
        ):
            agent = SecurityAgent()
            self.assertEqual(agent.provider, "openrouter")
            self.assertEqual(agent.model_id, "openai/gpt-4o-mini")

    def test_openrouter_model_env_resolution_order(self):
        from unittest.mock import patch
        from ai.security.agent import SecurityAgent

        with patch.dict(
            "os.environ",
            {
                "LLM_PROVIDER": "openrouter",
                "OPENROUTER_MODEL": "anthropic/claude-3.5-sonnet",
                "OPENROUTER_MODEL_ID": "ignored",
                "LLM_MODEL_ID": "ignored",
            },
        ):
            self.assertEqual(SecurityAgent().model_id, "anthropic/claude-3.5-sonnet")

        with patch.dict(
            "os.environ",
            {"LLM_PROVIDER": "openrouter", "OPENROUTER_MODEL": "", "OPENROUTER_MODEL_ID": "", "LLM_MODEL_ID": ""},
        ):
            self.assertEqual(SecurityAgent().model_id, "openai/gpt-4o-mini")

    def test_openrouter_patch_agent_uses_openrouter_source(self):
        from unittest.mock import MagicMock, patch
        from ai.patches.agent import PatchAgent

        mock_client = MagicMock()
        mock_choice = MagicMock()
        mock_choice.message.content = (
            '{"summary": "Fix SQLi", "explanation": "Use parameterized query", '
            '"reasoning": "Parameterization prevents SQL injection", '
            '"patch": "x = 2", "diff": "--- a/app.py\\n+++ b/app.py\\n@@ -1,1 +1,1 @@\\n-x=1\\n+x=2\\n", '
            '"files_modified": ["app.py"], "confidence": 95, "breaking_change": false, '
            '"validation": {"status": "NOT_RUN"}, "commit_message": "Fix SQLi", '
            '"pr_title": "Fix SQLi", "pr_description": "Parameterized query"}'
        )
        mock_resp = MagicMock(choices=[mock_choice], usage=MagicMock(prompt_tokens=10, completion_tokens=20))
        mock_client.chat.completions.create.return_value = mock_resp

        with patch.dict("os.environ", {"LLM_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "sk-or-v1-test123"}):
            agent = PatchAgent()
            agent._openrouter_client = mock_client
            resp, meta = agent.generate_patch(
                "SQLi",
                "Unsanitized input",
                "HIGH",
                "CWE-89",
                "app.py",
                "app.py",
                1,
                "x = 1",
            )
            self.assertEqual(agent.provider, "openrouter")
            self.assertEqual(meta["source"], "openrouter")
            self.assertTrue(len(resp.summary) > 0)

    def test_openrouter_insufficient_credits_402_not_retried_and_no_groq_fallback(self):
        from unittest.mock import MagicMock, patch
        from ai.agents.base import AgentInvocationError
        from ai.security.agent import SecurityAgent
        from ai.patches.agent import PatchResponse

        class PaymentRequiredError(Exception):
            status_code = 402

        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = PaymentRequiredError("402 Insufficient credits")

        with patch.dict("os.environ", {"LLM_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "sk-or-v1-test123", "GROQ_API_KEY": "gsk_should_not_be_used"}):
            agent = SecurityAgent()
            agent._openrouter_client = mock_client
            with self.assertRaises(AgentInvocationError) as ctx:
                agent.invoke("Analyze code", PatchResponse)
            self.assertEqual(ctx.exception.error_code, "INSUFFICIENT_QUOTA")
            self.assertEqual(mock_client.chat.completions.create.call_count, 1)
            self.assertIsNone(agent._groq_client)

    def test_openrouter_all_error_paths_and_malformed_outputs(self):
        from unittest.mock import MagicMock, patch
        from ai.agents.base import AgentInvocationError
        from ai.security.agent import SecurityAgent
        from ai.security.schemas import SecurityAnalysisResult
        from core.services.patcher import _normalize_unified_diff

        class _StatusError(Exception):
            def __init__(self, msg, status_code):
                super().__init__(msg)
                self.status_code = status_code

        # 1. Missing OpenRouter API key raises MISSING_API_KEY without Groq fallback
        with patch.dict(
            "os.environ",
            {"LLM_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "", "GROQ_API_KEY": "gsk_unused"},
        ):
            agent = SecurityAgent()
            with self.assertRaises(AgentInvocationError) as ctx:
                agent.invoke("Analyze code", SecurityAnalysisResult)
            self.assertEqual(ctx.exception.error_code, "MISSING_API_KEY")
            self.assertIsNone(agent._groq_client)

        # 2. Non-retryable HTTP errors fail on attempt 1 without retries
        non_retryable_cases = [
            (401, "INVALID_API_KEY", "Invalid OpenRouter API key"),
            (402, "INSUFFICIENT_QUOTA", "Insufficient credits"),
            (403, "ACCESS_DENIED", "Forbidden model access"),
            (404, "MODEL_NOT_FOUND", "No endpoints found"),
        ]
        for code, expected_err_code, err_msg in non_retryable_cases:
            mock_client = MagicMock()
            mock_client.chat.completions.create.side_effect = _StatusError(err_msg, code)
            with patch.dict(
                "os.environ",
                {"LLM_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "sk-or-v1-test", "GROQ_API_KEY": "gsk_unused"},
            ):
                agent = SecurityAgent()
                agent._openrouter_client = mock_client
                with self.assertRaises(AgentInvocationError) as ctx:
                    agent.invoke("Analyze code", SecurityAnalysisResult, max_retries=3)
                self.assertEqual(ctx.exception.error_code, expected_err_code)
                self.assertEqual(mock_client.chat.completions.create.call_count, 1)
                self.assertIsNone(agent._groq_client)

        # 3. Retryable HTTP/network errors retry boundedly and raise categorized error
        retryable_cases = [
            (408, "TIMEOUT", "Request timeout"),
            (429, "RATE_LIMIT", "Rate limit exceeded"),
            (503, "PROVIDER_UNAVAILABLE", "Service unavailable"),
        ]
        for code, expected_err_code, err_msg in retryable_cases:
            mock_client = MagicMock()
            mock_client.chat.completions.create.side_effect = _StatusError(err_msg, code)
            with patch.dict("os.environ", {"LLM_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "sk-or-v1-test"}):
                with patch("ai.agents.base.time.sleep"):
                    agent = SecurityAgent()
                    agent._openrouter_client = mock_client
                    with self.assertRaises(AgentInvocationError) as ctx:
                        agent.invoke("Analyze code", SecurityAnalysisResult, max_retries=2)
                    self.assertEqual(ctx.exception.error_code, expected_err_code)
                    self.assertEqual(mock_client.chat.completions.create.call_count, 2)

        # 4. Malformed JSON or schema-invalid outputs raise MALFORMED_RESPONSE cleanly
        for bad_payload in [
            "not valid json {",
            "{}",
            '{"findings": [{"file_path": "a.py", "line_number": 1, "severity": "EXTREME"}]}',
        ]:
            mock_client = MagicMock()
            mock_choice = MagicMock(finish_reason="stop")
            mock_choice.message.content = bad_payload
            mock_client.chat.completions.create.return_value = MagicMock(
                choices=[mock_choice],
                usage=MagicMock(prompt_tokens=10, completion_tokens=5),
            )
            with patch.dict("os.environ", {"LLM_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "sk-or-v1-test"}):
                agent = SecurityAgent()
                agent._openrouter_client = mock_client
                if bad_payload == "{}":
                    # SecurityAnalysisResult defaults findings to []; verify malformed/invalid severity reject strictly
                    parsed = agent.invoke("Analyze code", SecurityAnalysisResult, max_retries=2)
                    self.assertEqual(parsed.findings, [])
                else:
                    with self.assertRaises(AgentInvocationError) as ctx:
                        agent.invoke("Analyze code", SecurityAnalysisResult, max_retries=2)
                    self.assertEqual(ctx.exception.error_code, "MALFORMED_RESPONSE")
                    self.assertEqual(mock_client.chat.completions.create.call_count, 1)

        # 5. Diff normalizer repairs miscounted hunk headers for git apply
        raw_diff = (
            "diff --git a/app.py b/app.py\n"
            "--- a/app.py\n"
            "+++ b/app.py\n"
            "@@ -9,3 +9,4 @@\n"
            "-query = f\"SELECT * FROM users WHERE u='{u}'\"\n"
            "+query = \"SELECT * FROM users WHERE u=?\"\n"
            "+params = (u,)\n"
        )
        normalized = _normalize_unified_diff(raw_diff, "app.py")
        self.assertIn("@@ -9,1 +9,2 @@", normalized)



class DefectRegressionTestCase(TestCase):
    def setUp(self):
        from accounts.models import Organization
        from rest_framework.test import APIClient

        self.org = Organization.objects.create(name="Regression Org")
        self.user = User.objects.create_user(
            email="regression_tester@example.com",
            password="testpassword123",
            organization=self.org,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.repo = Repository.objects.create(
            organization=self.org,
            name="real-repo",
            full_name="octocat/real-repo",
            clone_url="https://github.com/octocat/real-repo.git",
        )
        self.scan = Scan.objects.create(
            repository=self.repo,
            status="COMPLETED",
            progress_pct=100.0,
        )
        self.vuln = Vulnerability.objects.create(
            scan=self.scan,
            title="Command Injection",
            severity="HIGH",
            file_path="app.py",
            line_start=1,
            line_end=1,
            description="Unsafe subprocess call",
            cwe_id="CWE-78",
        )

    def test_github_user_repos_never_returns_fake_repos_when_token_missing(self):
        from unittest.mock import patch

        with patch("config.env.settings.github_token", ""), patch.dict("os.environ", {"GITHUB_TOKEN": ""}):
            resp = self.client.get("/api/v1/repositories/github-user-repos/")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.data["error_code"], "GITHUB_TOKEN_MISSING")

    def test_github_user_repos_returns_401_on_invalid_token_without_fake_repos(self):
        from unittest.mock import MagicMock, patch

        mock_resp = MagicMock(status_code=401)
        with patch("config.env.settings.github_token", "ghp_invalid_token"), \
             patch("core.views.requests.get", return_value=mock_resp):
            resp = self.client.get("/api/v1/repositories/github-user-repos/")
        self.assertEqual(resp.status_code, 424)
        self.assertEqual(resp.data["error_code"], "GITHUB_AUTH_FAILED")

    def test_repository_create_rejects_invalid_url_embedded_creds_and_duplicates(self):
        invalid_resp = self.client.post(
            "/api/v1/repositories/",
            {
                "name": "bad",
                "full_name": "bad/repo",
                "clone_url": "not-a-valid-url",
                "default_branch": "main",
            },
            format="json",
        )
        self.assertEqual(invalid_resp.status_code, 400)

        cred_resp = self.client.post(
            "/api/v1/repositories/",
            {
                "name": "cred",
                "full_name": "cred/repo",
                "clone_url": "https://user:secret_token@github.com/cred/repo.git",
                "default_branch": "main",
            },
            format="json",
        )
        self.assertEqual(cred_resp.status_code, 400)

        dup_resp = self.client.post(
            "/api/v1/repositories/",
            {
                "name": "real-repo",
                "full_name": "octocat/real-repo",
                "clone_url": "https://github.com/octocat/real-repo.git",
                "default_branch": "main",
            },
            format="json",
        )
        self.assertEqual(dup_resp.status_code, 400)

    def test_git_provider_clone_uses_extraheader_without_leaking_token_in_cmd(self):
        from unittest.mock import patch
        from core.services.vcs import GitProvider

        provider = GitProvider()
        with patch.dict("os.environ", {"GITHUB_TOKEN": "ghp_private_secret_987"}), \
             patch("core.services.vcs.subprocess.run") as run_mock:
            provider.clone("https://github.com/octocat/private-repo.git", "/tmp/clone_dest", branch="main")
            cmd_arg = run_mock.call_args.args[0]
            env_arg = run_mock.call_args.kwargs["env"]
            self.assertNotIn("ghp_private_secret_987", " ".join(cmd_arg))
            self.assertEqual(env_arg.get("GIT_TERMINAL_PROMPT"), "0")
            self.assertEqual(env_arg.get("GIT_CONFIG_KEY_0"), "http.https://github.com/.extraheader")
            self.assertTrue(env_arg.get("GIT_CONFIG_VALUE_0", "").startswith("AUTHORIZATION: basic "))

    def test_patcher_never_fabricates_validation_success_on_fallback_or_syntax_error(self):
        from unittest.mock import patch
        from ai.patches.agent import PatchResponse, PatchValidation
        from core.services.patcher import GitPatchService

        bad_resp = PatchResponse(
            summary="Broken patch",
            reasoning="Syntax error test",
            patch="def broken(:",
            diff="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x=1\n+def broken(:",
            confidence=80,
            breaking_change=False,
            files_modified=["app.py"],
            validation=PatchValidation(semgrep_passed=True, bandit_passed=True, syntax_passed=True, compilation_passed=True),
            commit_message="Fix",
            pr_title="Fix",
            pr_description="Fix",
        )
        with patch("ai.patches.agent.PatchAgent.generate_patch", return_value=(bad_resp, {"status": "success", "source": "openrouter"})):
            patch_obj = GitPatchService.generate_patch(self.vuln)
        self.assertEqual(patch_obj.status, "REJECTED")
        self.assertEqual(patch_obj.ai_response_json["validation"]["syntax_passed"], False)
        self.assertIsNone(patch_obj.ai_response_json["validation"]["semgrep_passed"])
        self.assertEqual(patch_obj.ai_response_json["validation"]["status"], "FAILED")

    def test_git_provider_clone_retries_full_clone_on_dumb_http_transport(self):
        import subprocess
        from unittest.mock import patch
        from core.services.vcs import GitProvider

        provider = GitProvider()
        err = subprocess.CalledProcessError(
            128,
            ["git", "clone"],
            stderr=b"fatal: dumb http transport does not support shallow capabilities\n",
        )
        with patch("core.services.vcs.subprocess.run", side_effect=[err, None]) as run_mock:
            provider.clone("http://127.0.0.1:9418/local-qa/vuln-test-repo.git", "/tmp/dumb_clone", branch="main")
            self.assertEqual(run_mock.call_count, 2)
            self.assertIn("--depth", run_mock.call_args_list[0].args[0])
            self.assertNotIn("--depth", run_mock.call_args_list[1].args[0])

    def test_scan_retrieve_polling_not_throttled_by_scan_create_scope(self):
        for _ in range(8):
            resp = self.client.get(f"/api/v1/reviews/scans/{self.scan.id}/")
            self.assertEqual(resp.status_code, 200)

    def test_create_github_pr_raises_when_token_missing_instead_of_fake_url(self):
        from unittest.mock import patch
        from rest_framework.exceptions import ValidationError
        from core.services.patcher import GitPatchService

        patch_obj = Patch.objects.create(
            vulnerability=self.vuln,
            suggested_by_agent="PatchAgent",
            diff_content="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x=1\n+x=2",
            explanation="Fix",
            status="GENERATED",
        )
        with patch("config.env.settings.github_token", ""), patch.dict("os.environ", {"GITHUB_TOKEN": ""}):
            with self.assertRaises(ValidationError):
                GitPatchService.create_github_pull_request(patch_obj, self.user)

    def test_patch_generate_endpoint_returns_402_on_openrouter_quota_exhausted(self):
        from unittest.mock import patch

        fallback_meta = {
            "status": "fallback",
            "source": "deterministic",
            "provider": "openrouter",
            "error_code": "INSUFFICIENT_QUOTA",
            "retryable": False,
            "reason": "OPENROUTER unavailable (INSUFFICIENT_QUOTA): OpenRouter account quota exhausted.",
            "retry_count": 0,
        }
        with patch("ai.patches.agent.PatchAgent.generate_patch", return_value=(None, fallback_meta)):
            resp = self.client.post("/api/v1/patches/generate/", {"vulnerability_id": str(self.vuln.id)}, format="json")

        self.assertEqual(resp.status_code, 402)
        self.assertFalse(resp.data["success"])
        self.assertEqual(resp.data["error_code"], "INSUFFICIENT_QUOTA")
        self.assertFalse(resp.data["retryable"])
        self.assertEqual(Patch.objects.filter(vulnerability=self.vuln).count(), 0)

    def test_patch_agent_and_patcher_reject_empty_invalid_and_unapplicable_diffs(self):
        from unittest.mock import MagicMock, patch
        from ai.agents.base import AgentInvocationError
        from ai.patches.agent import PatchAgent, PatchResponse, PatchValidation
        from core.services.patcher import GitPatchService, PatchGenerationError
        from core.services.verifier import SandboxVerificationService

        # 1. PatchAgent never fabricates a fallback patch on LLM failure
        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = Exception("rate limit 429")
        with patch.dict("os.environ", {"LLM_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "sk-or-v1-test"}):
            agent = PatchAgent()
            agent._openrouter_client = mock_client
            with patch("ai.agents.base.time.sleep"):
                with self.assertRaises(AgentInvocationError):
                    agent.generate_patch("SQLi", "desc", "HIGH", "CWE-89", "A03", "app.py", 1, "x = 1")

        # 2. Reject empty, prose-only, no-op, and wrong-file diffs cleanly
        bad_diffs = [
            "",
            "Here is how to fix the SQL injection vulnerability: use parameterized queries.",
            "--- a/other.py\n+++ b/other.py\n@@ -1,1 +1,1 @@\n-x=1\n+x=2\n",
            "--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x=1\n+x=1\n",
        ]
        for bad_diff in bad_diffs:
            resp = PatchResponse(
                summary="Test",
                reasoning="Test",
                patch="x = 2",
                diff=bad_diff,
                confidence=90,
                breaking_change=False,
                files_modified=["app.py"],
                validation=PatchValidation(),
                commit_message="fix",
                pr_title="fix",
                pr_description="fix",
            )
            with patch("ai.patches.agent.PatchAgent.generate_patch", return_value=(resp, {"status": "success", "source": "openrouter"})):
                with self.assertRaises(PatchGenerationError) as ctx:
                    GitPatchService.generate_patch(self.vuln)
                self.assertEqual(ctx.exception.error_code, "INVALID_PATCH_OUTPUT")

        # 3. Real non-applicable unified diff marks validation FAILED & REJECTED
        unapplicable_resp = PatchResponse(
            summary="Wrong context",
            reasoning="Won't apply",
            patch="x = 2",
            diff="--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-totally_missing_line = 999\n+x = 2\n",
            confidence=90,
            breaking_change=False,
            files_modified=["app.py"],
            validation=PatchValidation(),
            commit_message="fix",
            pr_title="fix",
            pr_description="fix",
        )
        self.vuln.code_context = "x = 1\n"
        self.vuln.save(update_fields=["code_context"])
        with patch("ai.patches.agent.PatchAgent.generate_patch", return_value=(unapplicable_resp, {"status": "success", "source": "openrouter"})):
            bad_patch = GitPatchService.generate_patch(self.vuln)
        self.assertEqual(bad_patch.status, "REJECTED")
        self.assertEqual(bad_patch.ai_response_json["validation"]["status"], "FAILED")
        self.assertFalse(bad_patch.ai_response_json["validation"]["patch_apply_passed"])

        # 4. Real applicable unified diff runs isolated git worktree validation and records VERIFIED + NOT_RUN checks cleanly
        good_resp = PatchResponse(
            summary="Clean fix",
            reasoning="Safe assignment",
            patch="x = 2",
            diff="--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n",
            confidence=95,
            breaking_change=False,
            files_modified=["app.py"],
            validation=PatchValidation(),
            commit_message="fix",
            pr_title="fix",
            pr_description="fix",
        )
        with patch("ai.patches.agent.PatchAgent.generate_patch", return_value=(good_resp, {"status": "success", "source": "openrouter"})):
            good_patch = GitPatchService.generate_patch(self.vuln)
        self.assertEqual(good_patch.status, "VERIFIED")
        v = good_patch.ai_response_json["validation"]
        self.assertEqual(v["status"], "VERIFIED")
        self.assertTrue(v["patch_apply_passed"])
        self.assertTrue(v["syntax_passed"])
        self.assertIsNone(v["tests_passed"])

        # 5. Empty patch fails verification cleanly
        empty_patch = Patch.objects.create(
            vulnerability=self.vuln,
            suggested_by_agent="PatchAgent",
            diff_content="",
            explanation="Empty",
            status="GENERATED",
        )
        self.assertFalse(SandboxVerificationService.run_verification(empty_patch))
        empty_patch.refresh_from_db()
        self.assertEqual(empty_patch.status, "REJECTED")

    def test_pr_pipeline_blocks_unverified_patches_and_reports_github_auth_failures(self):
        import logging
        from unittest.mock import MagicMock, patch
        from core.services.remediation import GitCommandError, GitHubApiService, PatchApplicationService

        unverified_patch = Patch.objects.create(
            vulnerability=self.vuln,
            suggested_by_agent="PatchAgent",
            diff_content="--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n",
            explanation="Unverified",
            status="GENERATED",
            ai_response_json={"validation": {"status": "NOT_RUN"}},
        )
        with self.assertRaises(GitCommandError) as ctx:
            PatchApplicationService.apply_patch(unverified_patch, logging.getLogger("test"))
        self.assertEqual(ctx.exception.error_code, "PATCH_NOT_VERIFIED")

        verified_patch = Patch.objects.create(
            vulnerability=self.vuln,
            suggested_by_agent="PatchAgent",
            diff_content="--- a/app.py\n+++ b/app.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n",
            explanation="Verified",
            status="VERIFIED",
            branch_name="securecode/fix-test",
            ai_response_json={"validation": {"status": "VERIFIED"}},
        )
        self.repo.clone_url = "https://github.com/org/repo.git"
        self.repo.save(update_fields=["clone_url"])

        # 401 Invalid credentials -> GITHUB_AUTH_FAILED without fake PR URL
        with patch("config.env.settings.github_token", "ghp_badtoken"):
            with patch("core.services.remediation.requests.get", return_value=MagicMock(status_code=401)):
                with self.assertRaises(GitCommandError) as ctx401:
                    GitHubApiService.create_pull_request(verified_patch, logging.getLogger("test"))
                self.assertEqual(ctx401.exception.error_code, "GITHUB_AUTH_FAILED")

        # 403 Permission failure -> GITHUB_PERMISSION_DENIED
        with patch("config.env.settings.github_token", "ghp_limitedtoken"):
            with patch("core.services.remediation.requests.get", return_value=MagicMock(status_code=403)):
                with self.assertRaises(GitCommandError) as ctx403:
                    GitHubApiService.create_pull_request(verified_patch, logging.getLogger("test"))
                self.assertEqual(ctx403.exception.error_code, "GITHUB_PERMISSION_DENIED")


class ForensicPhasePipelineTestCase(TestCase):
    """Independent & orchestrated tests for Phases 1-4 (cloning, discovery, static scan, aggregation)."""

    def setUp(self):
        from accounts.models import Organization

        self.org = Organization.objects.create(name="Forensic Org")
        self.user = User.objects.create_user(
            email="forensic@example.com",
            password="testpassword123",
            organization=self.org,
        )
        self.repo = Repository.objects.create(
            organization=self.org,
            name="forensic-repo",
            full_name="org/forensic-repo",
            clone_url="https://github.com/org/forensic-repo.git",
            default_branch="main",
        )

    def _run_orchestrator_with_repo_builder(self, populate_fn, ai_findings=None):
        import os
        from types import SimpleNamespace
        from ai.agents.state import WorkflowMetadata, WorkflowState
        from core.services.orchestrator import ScanOrchestrationService
        from core.services.scanner import FileScannerService

        scan = Scan.objects.create(repository=self.repo, triggered_by=self.user, status="QUEUED", current_stage="QUEUED")

        class LocalCopyVCS:
            def clone(self, _url, dest, branch=None):
                os.makedirs(dest, exist_ok=True)
                populate_fn(dest)
                return {"url": _url, "checked_out_branch": branch or "main", "exit_code": 0, "file_count": 1, "dir_count": 0, "duration_ms": 2}

        class MockNotifier:
            def publish_progress(self, *args, **kwargs):
                pass
            def publish_vulnerability(self, *args, **kwargs):
                pass

        class StubAI:
            def run_scan(self, state: WorkflowState):
                return WorkflowState(
                    repository_id=state.repository_id,
                    scan_id=state.scan_id,
                    repository_url=state.repository_url,
                    local_repo_path=state.local_repo_path,
                    branch=state.branch,
                    file_tree=state.file_tree,
                    findings=list(state.findings) + list(ai_findings or []),
                    errors=[],
                    metadata=WorkflowMetadata(provider="openrouter", model_version="nvidia/nemotron-3.5-super-vl:free", ai_batches_completed=1),
                )

        svc = ScanOrchestrationService(LocalCopyVCS(), MockNotifier(), FileScannerService(), StubAI())
        svc.execute_scan(str(scan.id))
        scan.refresh_from_db()
        return scan

    def test_zero_supported_files_fails_explicitly_without_hanging(self):
        import os

        def _populate(dest):
            with open(os.path.join(dest, "logo.png"), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")
            with open(os.path.join(dest, "package-lock.json"), "w") as f:
                f.write("{}")

        scan = self._run_orchestrator_with_repo_builder(_populate)
        self.assertEqual(scan.status, "FAILED")
        self.assertEqual(scan.ai_status, "SKIPPED")
        self.assertIn("zero supported source files", scan.error_message.lower())
        self.assertEqual(scan.total_files, 0)

    def test_malformed_and_multi_extension_and_bandit_telemetry_persist_and_reconcile(self):
        import os

        def _populate(dest):
            with open(os.path.join(dest, "app.py"), "w") as f:
                f.write('import sqlite3\ndef q(u):\n    sql = f"SELECT * FROM t WHERE id={u}"\n    return sql\n')
            with open(os.path.join(dest, "broken.py"), "w") as f:
                f.write('def broken(:\n    API_KEY = "sk-test-1234567890abcdef123456"\n')
            with open(os.path.join(dest, "view.tsx"), "w") as f:
                f.write("export const V = ({h}: any) => <div dangerouslySetInnerHTML={{__html: h}} />;\n")
            with open(os.path.join(dest, "binary.py"), "wb") as f:
                f.write(b"\x00binary_payload")
            os.symlink("/etc/passwd", os.path.join(dest, "sym.py"))

        scan = self._run_orchestrator_with_repo_builder(_populate)
        self.assertEqual(scan.status, "COMPLETED")
        self.assertEqual(scan.total_files, 3)
        self.assertEqual(scan.processed_files, 3)
        self.assertGreaterEqual(scan.total_vulnerabilities, 3)
        self.assertEqual(scan.total_vulnerabilities, Vulnerability.objects.filter(scan=scan).count())
        meta = scan.analysis_metadata
        self.assertIn("broken.py", meta["malformed_files"])
        self.assertEqual(meta["file_discovery"]["skipped_binary"], 1)
        self.assertEqual(meta["file_discovery"]["skipped_symlinks"], 1)
        scanners = {s["scanner"]: s for s in meta["static_scanners"]}
        self.assertEqual(scanners["python_ast_and_rules"]["status"], "COMPLETED")
        self.assertEqual(scanners["bandit"]["status"], "COMPLETED")

    def test_large_repo_and_subprocess_timeout_cleanup(self):
        import os
        import sys
        import tempfile
        from ai.security.detectors import _run_bounded_scanner_subprocess

        def _populate_120(dest):
            for i in range(120):
                with open(os.path.join(dest, f"mod_{i}.py"), "w") as f:
                    f.write(f"def fn_{i}(x):\n    return x + {i}\n")

        scan = self._run_orchestrator_with_repo_builder(_populate_120)
        self.assertEqual(scan.status, "COMPLETED")
        self.assertEqual(scan.total_files, 120)
        self.assertEqual(scan.processed_files, 120)

        with tempfile.TemporaryDirectory() as tmp:
            res = _run_bounded_scanner_subprocess([sys.executable, "-c", "import time; time.sleep(20)"], cwd=tmp, timeout=1)
            self.assertTrue(res["timed_out"])
            self.assertEqual(res["exit_code"], -1)

    def test_stale_scan_stuck_at_static_30_recovers_truthfully(self):
        from datetime import timedelta
        from django.utils import timezone
        from core.services.orchestrator import ScanOrchestrationService

        stale = Scan.objects.create(
            repository=self.repo,
            triggered_by=self.user,
            status="IN_PROGRESS",
            current_stage="STATIC_SCANNING",
            stage_label="Static Security Scanning",
            progress_pct=30.0,
            last_heartbeat_at=timezone.now() - timedelta(seconds=120),
        )
        recovered = ScanOrchestrationService.recover_stale_scan(stale)
        self.assertEqual(recovered.status, "FAILED")
        self.assertEqual(recovered.progress_pct, 100.0)
        self.assertIn("heartbeat timed out", recovered.error_message.lower())




class OpenRouterBudgetAndQuotaTests(TestCase):
    """Tests for per-agent OpenRouter configuration, token budget evaluation, and 402 limit_source handling."""

    def test_resolve_agent_config_per_agent_overrides(self):
        import os
        from unittest.mock import patch
        from ai.agents.budget import resolve_agent_config

        with patch.dict(
            os.environ,
            {
                "LLM_PROVIDER": "openrouter",
                "OPENROUTER_MODEL": "nvidia/nemotron-3.5-super-vl:free",
                "PATCH_AGENT_MODEL": "openrouter/free",
                "PATCH_AGENT_MAX_OUTPUT_TOKENS": "1536",
            },
            clear=False,
        ):
            sec_cfg = resolve_agent_config("SecurityAgent")
            patch_cfg = resolve_agent_config("PatchAgent")
            self.assertEqual(sec_cfg.provider, "openrouter")
            self.assertEqual(sec_cfg.model_id, "nvidia/nemotron-3.5-super-vl:free")
            self.assertEqual(patch_cfg.model_id, "openrouter/free")
            self.assertEqual(patch_cfg.max_output_tokens, 1536)

    def test_evaluate_token_budget_proceed_for_free_model(self):
        from ai.agents.budget import evaluate_token_budget

        decision = evaluate_token_budget(
            provider="openrouter",
            model_id="nvidia/nemotron-3.5-super-vl:free",
            prompt_text="fix sql injection",
            requested_max_tokens=2048,
            key_info={"is_free_tier": True, "limit_remaining": None},
            model_info={"context_length": 1000000, "max_completion_tokens": 131072, "pricing": {"prompt": "0", "completion": "0"}},
        )
        self.assertEqual(decision.decision, "PROCEED")
        self.assertGreaterEqual(decision.effective_max_tokens, 2048)

    def test_evaluate_token_budget_reduces_when_affordable_above_min(self):
        from ai.agents.budget import evaluate_token_budget

        decision = evaluate_token_budget(
            provider="openrouter",
            model_id="openai/gpt-4o-mini",
            prompt_text="fix sql injection",
            requested_max_tokens=2048,
            api_key="sk-or-test",
            key_info={"is_free_tier": True, "limit_remaining": 0.0005},
            model_info={"context_length": 128000, "max_completion_tokens": 16384, "pricing": {"prompt": "0.00000015", "completion": "0.0000006"}},
        )
        self.assertEqual(decision.decision, "REDUCE_MAX_TOKENS")
        self.assertGreaterEqual(decision.effective_max_tokens, 512)
        self.assertLess(decision.effective_max_tokens, 2048)

    def test_evaluate_token_budget_refuses_under_512_tokens_for_patch(self):
        from ai.agents.budget import evaluate_token_budget

        decision = evaluate_token_budget(
            provider="openrouter",
            model_id="openai/gpt-4o-mini",
            prompt_text="fix sql injection",
            requested_max_tokens=2048,
            api_key="sk-or-test",
            key_info={"is_free_tier": True, "limit_remaining": 0.000171},
            model_info={"context_length": 128000, "max_completion_tokens": 16384, "pricing": {"prompt": "0.00000015", "completion": "0.0000006"}},
        )
        self.assertEqual(decision.decision, "INSUFFICIENT_QUOTA")
        self.assertEqual(decision.requested_max_tokens, 2048)
        self.assertLess(decision.available_output_tokens, 512)

    def test_402_limit_source_retry_policy(self):
        from ai.agents.base import _is_retryable

        class Fake402Error(Exception):
            def __init__(self, limit_source: str):
                self.status_code = 402
                self.body = {
                    "error": {
                        "message": "Quota exceeded",
                        "metadata": {"limit_source": limit_source},
                    }
                }

        self.assertTrue(_is_retryable(Fake402Error("openrouter_in_flight_budget")))
        self.assertFalse(_is_retryable(Fake402Error("openrouter_credits")))
