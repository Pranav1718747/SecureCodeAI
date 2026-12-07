# SecureCodeAI — Repository Evidence Map

**Audit Date:** 2026-12-07  
**Repository Branch:** `AI-1` (`HEAD: 8328c51`)  
**Scope:** Full source-code verification of `backend/`, `ai/`, `frontend/`, `docker/`, `tests/`, `.github/`, and deployment manifests (`render.yaml`, `start_render.sh`, `Procfile`, `railway.toml`).

> **Integrity Note:** Every claim below is verified directly against source files in the repository. No secrets, API keys, passwords, or `.env` values are included.

---

## 1. Verified Directory & Application Structure

| Area | Actual Path | Verified Contents |
| :--- | :--- | :--- |
| Django Config | `backend/config/` | `settings.py`, `urls.py`, `celery.py`, `asgi.py`, `wsgi.py`, `routing.py`, `env.py`, `logging.py` |
| Identity & Multi-Tenancy | `backend/accounts/` | `models.py` (`Organization`, `User`, `APIKey`), `views.py`, `serializers.py`, `permissions.py`, `services.py`, `signals.py`, `tasks.py`, `urls.py`, `tests.py` |
| Core Security Engine | `backend/core/` | `base_models.py` (`TimeStampedModel`), `models.py` (11 concrete models), `views.py`, `serializers.py`, `permissions.py`, `middleware.py`, `exceptions.py`, `consumers.py`, `signals.py`, `tasks.py`, `urls.py`, `tests.py`, `services/` (11 service files) |
| AI Multi-Agent Engine | `ai/` | `agents/` (`base.py`, `orchestrator.py`, `stream_agent.py`, `state.py`, `edges.py`, `errors.py`), `planner/`, `security/`, `critic/`, `patches/`, `knowledge/`, `memory/`, `evaluation/`, `prompts/` |
| Frontend App | `frontend/src/` | React 18.2 + TypeScript 5.0 + Vite 4.4.5 + Redux Toolkit + TailwindCSS + Recharts + `react-syntax-highlighter` |
| QA & AI Tests | `backend/qa_veteran_suite/`, `tests/ai/` | 4 QA pytest modules, 7 AI pytest modules, Django unit tests in `accounts/tests.py` & `core/tests.py` |
| Container & Deploy | `docker/`, root | `docker/docker-compose.yml`, `docker/backend.Dockerfile`, `docker/frontend.Dockerfile`, `docker/nginx.Dockerfile`, `nginx/default.conf`, `render.yaml`, `start_render.sh`, `Procfile`, `railway.toml`, `start_dev.sh` |

---

## 2. Complete Source Map: Files, Classes, and Functions

### 2.1 Django Configuration (`backend/config/`)
- `backend/config/settings.py`: `INSTALLED_APPS`, `MIDDLEWARE`, `DATABASES` (SQLite default, `dj_database_url` / `POSTGRES_*` override), `PASSWORD_HASHERS` (Argon2 first), `AUTH_USER_MODEL = 'accounts.User'`, `REST_FRAMEWORK` (`JWTAuthentication`, `IsAuthenticated`, `PageNumberPagination`, `ScopedRateThrottle`/`AnonRateThrottle`/`UserRateThrottle`, `custom_exception_handler`), `SIMPLE_JWT` (30m access, 7d refresh, `ROTATE_REFRESH_TOKENS=True`), `CACHES` (`LocMemCache`), `CHANNEL_LAYERS` (`RedisChannelLayer`, `InMemoryChannelLayer` when `TESTING=True`), `CELERY_*`.
- `backend/config/urls.py`: `health_check()`, `debug_github()`, Swagger/OpenAPI (`SpectacularAPIView`, `SpectacularSwaggerView`), `/api/v1/accounts/`, `/api/v1/`.
- `backend/config/celery.py`: `app = Celery("securecodeai")`, `config_from_object("django.conf:settings", namespace="CELERY")`, `autodiscover_tasks()`, `debug_task()`.
- `backend/config/asgi.py` & `backend/config/routing.py`: `ProtocolTypeRouter` (`http` + `websocket` via `AuthMiddlewareStack`), `ws/scans/<str:scan_id>/` -> `ScanStatusConsumer`.
- `backend/config/env.py`: `Settings(BaseSettings)` loading `PROJECT_ROOT / ".env"` via `python-dotenv` and `pydantic_settings`.
- `backend/config/logging.py`: `LOGGING` dict with `console` and `file` (`securecodeai_backend.log`) handlers.

### 2.2 Accounts & Multi-Tenancy (`backend/accounts/`)
- `backend/accounts/models.py`: `Organization`, `UserManager` (`create_user`, `create_superuser`), `User` (`AbstractUser` with `username = None`, `USERNAME_FIELD = "email"`), `APIKey`.
- `backend/accounts/serializers.py`: `OrganizationSerializer`, `UserSerializer`, `UserRegistrationSerializer`, `APIKeySerializer`, `CustomTokenObtainPairSerializer` (embeds `user` object in login JSON response, not inside JWT claims).
- `backend/accounts/views.py`: `CustomTokenObtainPairView`, `OrganizationViewSet`, `UserViewSet` (`create_enterprise_user`), `APIKeyViewSet` (`create`, `revoke`), `CurrentUserView`.
- `backend/accounts/permissions.py`: `IsOrgAdmin`, `IsSecurityLead`, `IsOrgMember` (object-level chain across `organization`, `repository`, `scan`, `vulnerability`), `HasAPIKeyScope`.
- `backend/accounts/services.py`: `UserService.provision_enterprise_user()` (`@transaction.atomic`), `APIKeyService.generate_key()`, `APIKeyService.validate_key()`.
- `backend/accounts/signals.py`: `revoke_api_keys_on_org_delete` (`pre_delete` on `Organization`).
- `backend/accounts/tasks.py`: `cleanup_expired_api_keys`, `send_sso_invitation_email`.

### 2.3 Core Engine (`backend/core/`)
- `backend/core/base_models.py`: `TimeStampedModel` (UUIDv4 `id` PK, `created_at` indexed, `updated_at`).
- `backend/core/models.py`: `RepositoryQuerySet` (`for_tenant`), `Repository`, `ZipUpload`, `Scan`, `Vulnerability`, `AgentLog`, `Patch`, `VerificationRun`, `AuditLog` (immutable via `save()`/`delete()` raising `ImmutableModelException`), `FeedbackEvent`, `FineTuningJob`, `ModelEvaluation`.
- `backend/core/middleware.py`: `TenantContextMiddleware` (`X-Tenant-ID` -> `request.tenant_org_id`), `AuditLoggingMiddleware` (logs non-safe authenticated HTTP methods via `AuditLoggerService.log_event`).
- `backend/core/permissions.py`: `APIKeyAuthentication` (`X-SecureCode-Api-Key`), `HasAPIKeyScope`.
- `backend/core/exceptions.py`: `SecureCodeBaseException`, `TenantAccessDeniedException`, `InvalidAPIKeyException`, `ResourceNotFoundException`, `RateLimitExceededException`, `ImmutableModelException`, `custom_exception_handler()`.
- `backend/core/consumers.py`: `ScanStatusConsumer` (`connect`, `disconnect`, `scan_update`, `agent_update`).
- `backend/core/signals.py`: `notify_scan_update` (`post_save` on `Scan`), `notify_repository_update` (`post_save` on `Repository`).
- `backend/core/tasks.py`: `execute_langgraph_scan`, `watchdog_stuck_scans`, `generate_vulnerability_analysis`, `extract_zip_upload_task`, `generate_patch_task`, `run_verification_task`, `export_audit_logs_task`, `poll_sagemaker_jobs`, `run_benchmark_task`.
- `backend/core/views.py`: `HealthCheckView`, `RepositoryViewSet`, `ZipUploadView`, `GitHubWebhookAPIView`, `ScanViewSet` (`throttle_scope = 'scan'`), `VulnerabilityViewSet` (`toggle_false_positive`, `analysis`), `PatchViewSet` (`apply_pr`, `create_pr_preview`, `generate`), `VerificationRunViewSet`, `AuditLogViewSet`, `FeedbackEventViewSet`, `FineTuningJobViewSet`, `ModelEvaluationViewSet`.
- `backend/core/services/orchestrator.py`: `trigger_scan()`, `ScanOrchestrationService` (`execute_scan`, `mark_false_positive`).
- `backend/core/services/vcs.py`: `GitProvider.clone()` (shallow `--depth 1` clone).
- `backend/core/services/scanner.py`: `FileScannerService.generate_file_tree()` (filters dirs, extensions, 100 KB max file size).
- `backend/core/services/notifier.py`: `WebSocketNotifier.publish_progress()`.
- `backend/core/services/patcher.py`: `GitPatchService.generate_patch()`, `GitPatchService.create_github_pull_request()`.
- `backend/core/services/remediation.py`: `GitService`, `GitVerificationService`, `BranchService`, `CommitService`, `PatchApplicationService.apply_patch()`, `GitHubApiService.create_pull_request()`, `PullRequestPreviewService.generate_preview()`, `analyze_git_error()`, `GitCommandError`.
- `backend/core/services/verifier.py`: `SandboxVerificationService` (`run_verification`, `run_bandit`, `run_semgrep`, `check_syntax`).
- `backend/core/services/ingestion.py`: `RepositoryIngestionService` (`process_zip_upload`, `process_github_webhook`, `clone_repository`).
- `backend/core/services/audit.py`: `AuditLoggerService` (`log_event`, `export_audit_trail`).
- `backend/core/services/training.py`: `TrainingPipelineService` (`trigger_sagemaker_job`, `poll_job_status`, `prepare_dataset`).
- `backend/core/services/evaluation.py`: `EvaluationService` (`run_benchmarks`, `compare_models`).

### 2.4 AI Multi-Agent Package (`ai/`)
- `ai/agents/base.py`: `BaseAgent` (lazy `Groq` client, `invoke()`, `invoke_with_metadata()`, `_parse_response()`, `_is_retryable()`, exponential backoff `delay *= backoff_factor` starting at `1.0s`, `response_format={"type": "json_object"}`), `AgentInvocationError`.
- `ai/agents/orchestrator.py`: `ScanOrchestrator` (LangGraph `StateGraph(WorkflowState)` with 2 active nodes: `plan_scan` -> `process_file` conditional loop).
- `ai/agents/stream_agent.py`: `StreamAgent` (`BATCH_SIZE = 5`, daemon `progress_thread`, `SecurityAgent.analyze_batch`, `CriticAgent.validate_finding`, `Vulnerability.objects.bulk_create`, `F('total_vulnerabilities') + len(...)`, `_bulk_save_and_stream`).
- `ai/agents/state.py`: `WorkflowState`, `AgentError`, `WorkflowMetadata`.
- `ai/agents/edges.py`: `should_retry_security` (exists + unit tested, not wired into `ScanOrchestrator.build_graph()`).
- `ai/planner/`: `PlannerAgent` (`generate_plan`, `run`), `logic.py` (`classify_file_type`, `calculate_risk_priority`, `construct_batches`), `state.py` (`ScanPlan`, `ScanBatch`, `FileType`).
- `ai/security/`: `SecurityAgent` (`model_id="llama-3.1-8b-instant"`, `analyze_file_content`, `analyze_batch`, `generate_analysis`, `run`), `detectors.py` (`SECURITY_RULES`, `scan_file_heuristics`), `report_generator.py` (`generate_full_report`, `generate_fallback_fix`), `schemas.py` (`Finding`, `SecurityAnalysisResult`, `SeverityLevel`, `OWASPCategory`).
- `ai/critic/`: `CriticAgent.validate_finding()` (deterministic rules only; LLM critic disabled), `validators.py` (`validate_finding_rules`), `schemas.py` (`ValidationResult`, `RejectionCode`, `QualityScore`).
- `ai/patches/agent.py`: `PatchAgent` (`model_id="llama-3.3-70b-versatile"`, `temperature=0.1`, `generate_patch`), `PatchResponse`, `PatchValidation`.
- `ai/knowledge/`: `KnowledgeAgent` (`model_id="llama-3.3-70b-versatile"`), `VectorRetriever` (Jaccard word-overlap similarity, NOT vector embeddings), `OWASP_KNOWLEDGE_CATALOG` (4 entries: CWE-89, CWE-79, CWE-798, CWE-95).
- `ai/memory/`: `ShortTermMemory`, `LongTermMemory` (in-memory Pydantic stores, unused in active `ScanOrchestrator`).
- `ai/evaluation/agent.py`: `BenchmarkRunner.run_benchmarks()` (simulated hash-based scores).

---

## 3. Feature Verification Matrix

### 3.1 Fully Verified & Implemented
1. **14 Concrete ORM Models + 1 Abstract Base** (`accounts/models.py`, `core/models.py`, `core/base_models.py`).
2. **JWT Authentication & Refresh Rotation** (`rest_framework_simplejwt`, 30-min access, 7-day refresh, `ROTATE_REFRESH_TOKENS=True`, Argon2 password hashing).
3. **Shared-Database Shared-Schema Row-Level Multi-Tenancy** via `Organization` FK filtering in ViewSet `get_queryset()` + `IsOrgMember` / `IsOrgAdmin` / `IsSecurityLead`.
4. **Immutable `AuditLog` + `AuditLoggingMiddleware`** (blocks updates/deletes in ORM, logs non-GET/HEAD/OPTIONS requests, masks `password`).
5. **Async Scan Pipeline via Celery + Redis + LangGraph + StreamAgent**:
   - `POST /api/v1/reviews/scans/` -> `trigger_scan()` -> `execute_langgraph_scan.delay(scan.id)` -> `ScanOrchestrationService.execute_scan()` -> `GitProvider.clone()` -> `FileScannerService.generate_file_tree()` -> `ScanOrchestrator.run_scan()`.
   - Real-time WebSocket progress streaming via `channels_redis.core.RedisChannelLayer` and `ScanStatusConsumer`.
6. **Hybrid Vulnerability Detection**: 4 regex heuristic rules (`CWE-89`, `CWE-79`, `CWE-798`, `CWE-95`) + batched Groq LLM analysis (`SecurityAgent.analyze_batch`, `llama-3.1-8b-instant`, `BATCH_SIZE=5`) + deterministic `CriticAgent` quality filtering.
7. **AI Remediation & Fallback**: `PatchAgent.generate_patch()` via Groq (`llama-3.3-70b-versatile`) with retry classification, exponential backoff, and deterministic `generate_fallback_fix()` fallback.
8. **Real GitHub PR Creation Pipeline**: `PatchViewSet.create_pr_preview()` -> `PatchApplicationService.apply_patch()` (clones repo to `/tmp/securecode/workspaces/<patch_id>`, checks merge-base, creates branch `securecode/fix-...`, applies patch, commits, pushes with branch-collision retry) -> `GitHubApiService.create_pull_request()`.
9. **DRF Rate Limiting**: Global `AnonRateThrottle` (`10/hour`), `UserRateThrottle` (`1000/day`), and `ScopedRateThrottle` (`scan`: `5/minute` on `ScanViewSet`) backed by `LocMemCache`.
10. **512 MB RAM Free-Tier Render Deployment**: `render.yaml` + `start_render.sh` runs Celery (`--concurrency=1`) and Daphne ASGI inside a single free-tier web service alongside Render managed PostgreSQL and Redis.

### 3.2 Partially Implemented / Stubbed
1. **Security Patch Validation (`Patcher` & `Verifier`)**:
   - `GitPatchService.generate_patch()` hardcodes `compilation_passed=True`, `bandit_passed=True`, `semgrep_passed=True`, `syntax_passed=True`; `ast.parse` only executes if a `ZipUpload.extracted_path` exists on disk (absent for Git-cloned repos).
   - `SandboxVerificationService.run_bandit()` spins up `python:3.11-alpine` with `network_disabled=True` while running `pip install bandit`, and writes `patch.diff_content` (a diff, not Python code) to `target.py`. `run_semgrep()` is a stub returning `(True, "Semgrep passed", 0)`. Neither is invoked automatically during `PatchViewSet.generate()`.
2. **ZIP Upload & GitHub Webhook Ingestion (`ingestion.py`)**:
   - `process_zip_upload()` sets `s3_object_key` string and marks `COMPLETED` without uploading to S3 or extracting the archive (`extract_zip_upload_task` is also a status-toggle stub).
   - `process_github_webhook()` does not verify `X-Hub-Signature-256` HMAC and only logs push events without triggering scans.
3. **API Key Authentication (`APIKeyAuthentication`)**:
   - Defined in `core/permissions.py` and `accounts/services.py` (`APIKey` model + SHA-256 hashing), but NOT registered in `REST_FRAMEWORK['DEFAULT_AUTHENTICATION_CLASSES']` or any ViewSet `authentication_classes`.
4. **Tenant Context Middleware (`TenantContextMiddleware`)**:
   - Reads `X-Tenant-ID` into `request.tenant_org_id`, but ViewSets ignore it and filter directly by `request.user.organization`.
5. **Knowledge RAG (`ai/knowledge/`)**:
   - Uses in-memory Jaccard keyword similarity over 4 hardcoded `OWASP_KNOWLEDGE_CATALOG` entries (not `pgvector` embeddings), and `KnowledgeAgent` is instantiated in `StreamAgent.__init__` without being called in `StreamAgent.run()`.
6. **Training & Evaluation (`training.py`, `evaluation.py`, `ai/evaluation/agent.py`)**:
   - `TrainingPipelineService` simulates SageMaker jobs and S3 dataset paths locally; `BenchmarkRunner.run_benchmarks()` computes deterministic hash-based mock scores.
7. **Token Blacklisting / Revocation**:
   - `ROTATE_REFRESH_TOKENS=True` is set, but `rest_framework_simplejwt.token_blacklist` is NOT in `INSTALLED_APPS` and `BLACKLIST_AFTER_ROTATION` is not enabled.

### 3.3 Not Found in Repository
- **Tree-sitter AST parsing**: `tree_sitter` is NOT in `requirements.txt` and NOT imported anywhere in `backend/` or `ai/`.
- **Automated Bandit/Semgrep scanning during scan execution**: `bandit` and `semgrep` are in `requirements.txt`, NOT invoked in `FileScannerService` or `ScanOrchestrator`.
- **Docker Compose healthchecks / restart policies**: Not configured in `docker/docker-compose.yml`.
- **Celery Beat scheduler**: Periodic tasks (`watchdog_stuck_scans`, `cleanup_expired_api_keys`, `poll_sagemaker_jobs`) exist as `@shared_task`, but `CELERY_BEAT_SCHEDULE` is not configured.
- **Automated unit tests for cross-tenant isolation, true concurrent race conditions, or rate-limit 429 behavior**: Not verified in existing tests.

---

## 4. Discrepancies Between Documentation / Frontend and Source Code

| Topic | README.md / Docs / Frontend Claim | Actual Source Code Reality |
| :--- | :--- | :--- |
| **LLM Model for Scanning** | README says Groq Llama 3.3 70B powers scanning & patching; `.env.example` has `LLM_MODEL_ID=llama-3.1-8b-instant`. | `SecurityAgent`, `PlannerAgent`, `CriticAgent`, `BaseAgent` default to `llama-3.1-8b-instant` (commit `7a9f61b`). `PatchAgent`, `KnowledgeAgent`, `BenchmarkRunner` default to `llama-3.3-70b-versatile`. |
| **Backend Directory Layout** | README lists 13 backend apps (`repositories/`, `reviews/`, `patches/`, `verification/`, `ai/`, `api/`, etc.). | Consolidated in commit `7eb82a9` into 2 Django apps: `backend/accounts/` and `backend/core/`. |
| **Static Analysis (Tree-sitter, Semgrep, Bandit)** | README describes Tree-sitter AST slicing + Semgrep/Bandit regression scans on every patch. | No Tree-sitter in codebase; scanning uses `ai/security/detectors.py` (4 regex rules) + LLM; `Patcher` validation flags are hardcoded `True`; `Verifier.run_semgrep()` is a stub. |
| **Multi-Agent Graph Topology** | README describes a 10-agent loop with Critic -> Re-run Patch Generator (max 3). | `ScanOrchestrator.build_graph()` has 2 nodes: `plan_scan` (`PlannerAgent`) -> `process_file` loop (`StreamAgent` calling `SecurityAgent` + deterministic `CriticAgent`). |
| **Cache Backend** | README / older config implied Redis cache. | `settings.py` (commit `8328c51`) uses `LocMemCache` in all environments (`REDIS_URL` is used for Celery & Channels only). |
| **Frontend `apiEndpoints.ts` vs URLs** | `REGISTER` (`/accounts/register/`), `REPOSITORY_UPLOAD_ZIP` (`upload_zip/`), `EVALUATIONS` (`/evaluation/evaluations/`). | Actual URLs: `/api/v1/accounts/users/create_enterprise_user/`, `/api/v1/repositories/upload-zip/`, `/api/v1/evaluation/`. |
| **Frontend Refresh URL** | `frontend/src/services/api.ts` line 39. | Hardcodes `http://127.0.0.1:8000/api/v1/accounts/token/refresh/` instead of `VITE_API_BASE_URL`. |
| **Secret Key Env Var** | `.env.example` defines `DJANGO_SECRET_KEY`. | `backend/config/settings.py` reads `SECRET_KEY`. |
| **Docker Compose vs Render** | `docker/docker-compose.yml` defines 5 services (`postgres`, `redis`, `backend`, `celery_worker`, `frontend`), no `nginx` service despite `nginx.Dockerfile` existing. | `render.yaml` + `start_render.sh` combines Daphne + Celery (`--concurrency=1`) into 1 free-tier container + managed Postgres + managed Redis + static frontend. |

---

## 5. Performance Claims & Evidence

| Claim | Source / Evidence Found | Verification Status |
| :--- | :--- | :--- |
| **~30-second latency reduction** | `ai/critic/agent.py` docstring + commit `836546b`: LLM-based `CriticAgent` was failing every call due to a Pydantic `ValidationResult` schema mismatch, burning 3 retries + backoff (~30s wasted per finding). Replaced with instant `validate_finding_rules()`. Also `StreamAgent` switched to `BATCH_SIZE=5`, `bulk_create`, and `F()` updates. | **Mechanism Verified in Code & Git; Quantitative Benchmarks NOT Verified** (no stored before/after timing logs in repo; `backend/scripts/profile_scan.py` exists without saved output). |
| **Redis throttle latency elimination** | Commit `8328c51`: switched `CACHES` from `RedisCache` to `LocMemCache` to eliminate Redis round-trip latency on DRF throttles. | **Verified in `settings.py` & git commit `8328c51`** (trade-off: per-process counters). |
| **512 MB RAM optimization** | Commit `bcd6705` & `8328c51`: combined Celery + Daphne in `start_render.sh` with `--concurrency=1`; remote Groq inference avoids local model weights. | **Verified in `render.yaml`, `start_render.sh`, `ai/agents/base.py`** (no recorded RSS memory measurements in repo). |
| **Cross-Tenant IDOR Gap** | `backend/core/views.py` lines 361–371 (`PatchViewSet.generate`) queries `Vulnerability.objects.get(id=vuln_id)` without filtering by `request.user.organization`. | **Verified Security Gap in Code** (contrast with `VulnerabilityViewSet.get_queryset()` which does filter by org). |

---

## 6. Test Suite Execution Observations (2026-12-07)

- `python3 backend/manage.py test core accounts -v 2`: **11/11 passed** (in-memory SQLite; `CoreEndpointsTestCase` & `CoreCeleryTasksTestCase` + placeholder `AccountsTestCase`).
- `python3 -m pytest -v` (`testpaths = backend/qa_veteran_suite` in `pytest.ini`): **8/8 passed** (`TestAPIBruteforce`, `TestAsyncCeleryRace`, `TestAIPipelineHallucination`, `TestWebSocketStorm`). Note: `test_02_async_celery_race.py` executes sequentially with `CELERY_TASK_ALWAYS_EAGER=True`, and `test_04_websocket_storm.py` catches connection errors and `assert True` when no live server is running.
- `python3 -m pytest tests/ai -v`: **Collection error** in `tests/ai/test_agents.py` (`ImportError: VulnerabilitySeverity`, legacy name for `SeverityLevel`); `tests/ai/test_base_agent.py` mocks legacy `_bedrock_client` instead of `_groq_client`. `tests/ai/` is excluded from `pytest.ini` `testpaths` and CI.

