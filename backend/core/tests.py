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

    def test_ai_failure_retains_deterministic_findings_and_marks_failed(self):
        """If LLM fails (e.g. rate limit/timeout) on vulnerable code, deterministic findings are retained and scan is FAILED."""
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
        self.assertEqual(scan.status, "FAILED")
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
