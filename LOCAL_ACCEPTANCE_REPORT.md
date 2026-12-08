# SecureCodeAI Local End-to-End Repair & Acceptance Report

## 1. Git Branch & Scope Boundaries
- **Branch:** `local-qa-mission` (main branch untouched; zero commits pushed to GitHub; zero Render deployments or production DB/env modifications).
- **Local Services Orchestrated & Stopped Cleanly:**
  - Redis (`localhost:6379`)
  - Daphne ASGI (`127.0.0.1:8000`) with isolated `<scratch>/local_qa.sqlite3`
  - Celery worker (`celery -A config worker -l INFO --pool=solo --without-gossip --without-mingle --without-heartbeat`)
  - Vite frontend (`127.0.0.1:3000`)
  - Disposable bare Git HTTP host (`127.0.0.1:9418/local-qa/vuln-test-repo.git`)

## 2. Root Causes Identified
1. **Model Configuration & Credit Tier Mismatch:**
   - Verified `OPENROUTER_API_KEY` (`len: 73`) via `GET https://openrouter.ai/api/v1/auth/key` (`200 OK`): key is `is_free_tier: true` with ~290 remaining paid tokens. Paid `openai/gpt-4o-mini` passes minimal 64-token completion (`200 OK`) but rejects standard 2048-token requests with `HTTP 402 Payment Required`. `nvidia/nemotron-3.5-super-vl:free` (configured in local `.env`) is active and `$0` free-tier capable (`HTTP 200 OK`).
   - Provider/model resolution logic was duplicated between `ai/agents/base.py` and `backend/core/services/orchestrator.py` without rejecting invalid `LLM_PROVIDER` values.
2. **Fake Fallback Patch Leakage & Missing Diff Validation (`ai/patches/agent.py`, `backend/core/services/patcher.py`, `frontend/src/services/patchService.ts`):**
   - `PatchAgent.generate_patch` returned a fabricated `# Fallback fixed code\npass` response (`"This is a fallback explanation due to an LLM invocation error."`) on LLM failures, and `patchService.ts` constructed synthetic `fallback-*` client patches on backend failure.
   - `GitPatchService.generate_patch` did not reject empty diffs, prose explanations lacking unified diff hunks, wrong-file diffs, or no-op diffs.
   - `GitPatchService.generate_patch` ignored `repo.clone_url` and `vulnerability.code_context` on Git-cloned repositories when `ZipUpload` was absent, sending only 1-line `vulnerability.snippet` to `PatchAgent`.
3. **False Verification Success & Missing Isolated Worktree Checks (`backend/core/services/verifier.py`, `AIPatchTab.tsx`):**
   - `AIPatchTab.tsx` hardcoded `Verification Status: Passed` whenever `patch.status !== 'REJECTED'` (even when validation had not run or diff was empty), and `PullRequestTab.tsx` hardcoded `"Verified Safe"`.
   - `SandboxVerificationService.run_semgrep` returned a hardcoded `(True, "Semgrep passed", 0)`. Meanwhile the local Python 3.14 `semgrep` binary crashes on invocation without a local config (`pysemgrep` Traceback), which previously turned a CLI crash into a false `FAILED`/`REJECTED` result when invoked unguarded.
   - Validation previously checked an unapplied code string (`ast.parse(response.patch)`) rather than cloning/seeding an isolated temporary Git worktree, testing `git apply --check`, compiling the full patched file, and comparing pre/post Bandit findings on touched lines.
4. **Pull Request Pipeline Gaps (`backend/core/services/remediation.py`, `backend/core/views.py`, `frontend/src/pages/Review.tsx`):**
   - `PatchApplicationService.apply_patch` did not verify `patch.status == 'VERIFIED'`, used raw line slicing (`lines[line_start-1:line_end]`) instead of `git apply`, and relied on `apply_pr` bypassing cloning/applying completely.
   - `AIPatchTab.tsx` / `Review.tsx` shared one `error` state between patch generation and PR creation, causing `Back to Patch` to trigger `onGenerate()` and `Regenerate Patch` to hit cached `PatchViewSet.generate()` results.
5. **Pydantic `ValidationError` & Semgrep Error Classification (`ai/agents/base.py`):**
   - `ValidationError` (a `ValueError` subclass whose messages often contain `"missing"`) previously matched the `MISSING_API_KEY` branch before `MALFORMED_RESPONSE`. `408 TIMEOUT` and OpenRouter `404` `"No endpoints found"` were also misclassified or marked non-retryable.

## 3. Exact Fixes Implemented & Files Changed
- [ai/agents/base.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/ai/agents/base.py): Added canonical `resolve_llm_provider()` / `resolve_llm_model()`, `:free` reasoning token cap (`max(self.max_tokens, 16384)` + `"reasoning": {"effort": "low"}`), `ValidationError` -> `MALFORMED_RESPONSE` ordering fix with redacted details, `403 ACCESS_DENIED`, `408` retryable `TIMEOUT`, and `"No endpoints found"` -> `MODEL_NOT_FOUND`.
- [backend/core/services/orchestrator.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/orchestrator.py): Unified provider/model resolution on `resolve_llm_provider()` / `resolve_llm_model()`, added `ACCESS_DENIED` & `MALFORMED_RESPONSE` to prioritized fatal AI errors while keeping `PARTIAL_SUCCESS` (`ai_status="DEGRADED"`) when deterministic static findings exist.
- [ai/patches/agent.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/ai/patches/agent.py): Removed fake fallback patch generation (raises `AgentInvocationError` cleanly on LLM failure) and strengthened prompt instructions for DB placeholder consistency (`?` for `sqlite3`), coupled calls, and valid unified diffs.
- [backend/core/services/patcher.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/patcher.py): Added `_normalize_unified_diff()`, `_validate_real_diff_payload()`, repo clone/`code_context` retrieval, metadata persistence (`provider`, `model_id`, `generation_status`, `generated_at`), immediate execution of `SandboxVerificationService.run_verification()`, and strict `VERIFIED` guard on PR creation.
- [backend/core/services/verifier.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/verifier.py): Replaced snippet checks & fake `run_semgrep()` with isolated temporary Git worktree validation (`git apply --check && git apply`, `python3 -m py_compile` + `ast.parse`, diff-scoped `bandit -q -f json`, local `.semgrep.yml`-gated `semgrep`, `pytest` only when test files exist), persisting `VerificationRun` rows and structured `checks` with exact commands and exit codes; skipped tools remain strictly `NOT_RUN` (`None`).
- [backend/core/services/remediation.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/remediation.py): Enforced `VERIFIED` & non-empty diff precondition, switched patch application strictly to `git apply --check && git apply`, used `http.https://github.com/.extraheader` instead of credential URLs, differentiated `401 GITHUB_AUTH_FAILED` / `403 GITHUB_PERMISSION_DENIED` / `GITHUB_REMOTE_REQUIRED`, and persisted `pull_request_url` only after GitHub API `201` (or existing open PR).
- [backend/core/views.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/views.py): Excluded `REJECTED`/empty/legacy fallback patches from reuse, added `force` regeneration support, added `POST /api/v1/patches/{id}/verify/`, routed `apply_pr` through full `PatchApplicationService` + `PullRequestPreviewService`, and forwarded `metadata` cleanly.
- [frontend/src/types/scan.ts](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/types/scan.ts), [patchService.ts](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/services/patchService.ts), [Review.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/pages/Review.tsx), [AIPatchTab.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/workspace/tabs/AIPatchTab.tsx), [ValidationTab.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/workspace/tabs/ValidationTab.tsx), [PullRequestTab.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/workspace/tabs/PullRequestTab.tsx): Removed client-side `fallback-*` synthesis and hardcoded `'Passed'`/`'Verified Safe'` labels; separated `generationError` vs `prError`; wired real `verifyPatch()` (`Run`/`Re-run Validation`), command output evidence rendering, `force` regeneration, and `sessionStorage` reload persistence.
- [backend/core/tests.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/tests.py): Fixed broken mock schema in `test_openrouter_patch_agent_uses_openrouter_source` and added `test_openrouter_all_error_paths_and_malformed_outputs`, `test_patch_agent_and_patcher_reject_empty_invalid_and_unapplicable_diffs`, and `test_pr_pipeline_blocks_unverified_patches_and_reports_github_auth_failures`.

## 4. Live Execution & Verification Evidence (Non-Mocked Unless Noted)
- **OpenRouter Key & Model Probes:**
  - `GET https://openrouter.ai/api/v1/auth/key` -> `200 OK` (`is_free_tier: true`).
  - `POST https://openrouter.ai/api/v1/chat/completions` with `openai/gpt-4o-mini` (`max_tokens=64`) -> `HTTP 200 OK`.
  - `POST https://openrouter.ai/api/v1/chat/completions` with `nvidia/nemotron-3.5-super-vl:free` -> `HTTP 200 OK`; full batch scan test (`task-1901`) parsed all 11 findings (`SecurityAnalysisResult`, `completion_tokens=5503`).
- **Live Browser Customer Journey (Headless Chromium CDP on `http://127.0.0.1:3000`, `scanId: 8975893e-827e-4f6c-89ec-25cfa0c695`):**
  - Static scan preserved **5 deterministic findings** cleanly; when OpenRouter's free model intermittently returned malformed JSON on that scan batch (`ai_status=DEGRADED`), UI showed honest `Partial Success (Static Findings Preserved)` banner (`hasPartialBanner: true`, `hasFailedBanner: false`) instead of hiding AI failure. (Prior live scan `867ff09a-3eab-40b2-9bb0-f22a5d0927c7` also proved full `COMPLETED`/`COMPLETED` AI enrichment with 8 persisted vulnerabilities and 5,223 tokens.)
  - **Live OpenRouter Patch Generation (`Patch ID: 81bae56ed2ef49418dccef4267e16519`, `POST /api/v1/patches/generate/` -> `201 Created`, 36,253 ms, `4,054` completion tokens, model `nvidia/nemotron-3.5-super-vl:free`):**
    ```diff
    diff --git a/app.py b/app.py
    --- a/app.py
    +++ b/app.py
    @@ -8,5 +8,5 @@ def get_user(username: str):
         conn = sqlite3.connect(":memory:")
         cur = conn.cursor()
    -    query = f"SELECT id, email FROM users WHERE username = '{username}'"
    -    cur.execute(query)
    +    query = "SELECT id, email FROM users WHERE username = ?"
    +    cur.execute(query, (username,))
         return cur.fetchall()
    ```
  - **Real Isolated Worktree Validation & Re-run (`VerificationRun` DB rows + `validation.checks`):**
    - `Patch Applicability`: `git apply --check && git apply` -> `PASSED (exit 0, 51 ms, git_clone)`
    - `Syntax Compilation`: `python3 -m py_compile app.py` -> `PASSED (exit 0, 66 ms)`
    - `Bandit Security Scan`: `bandit -q -f json app.py` -> `PASSED (exit 0, 183 ms, pre_issues=6, post_issues=5, touched_line_issues=0)`
    - `Semgrep SAST Scan`: `NOT_RUN` (`No local Semgrep ruleset (.semgrep.yml) configured`)
    - `Targeted Test Suite`: `NOT_RUN` (`No repository test files present to execute`)
    - Both initial generation and clicking `Re-run Validation` in UI persisted `VerificationRun` (`SYNTAX_CHECK`, `BANDIT`, exit `0`) and rendered `Patch Verified Safe` + `Not Run` badges truthfully.
  - **Pull Request Creation Attempt:** Cloned `http://127.0.0.1:9418/local-qa/vuln-test-repo.git`, created branch `securecode/fix-8975893e-e7a0c03f`, applied unified diff cleanly, created commit `06df9b5`, then failed honestly on read-only HTTP `git push` -> UI showed `"Git Operation Failed"` with `"Back to Patch"` + `"Retry Request"` and zero fake PR URLs (`pull_request_url=None`).
  - **Reload & Console:** Zero browser console errors (`CONSOLE ERRORS: []`); page reload preserved `VULNERABILITY EXPLORER`, selected finding, and `Patch Ready`.

## 5. Automated Suite Results (Run After Final Code Edit)
- **Django Check & Migrations:** `python3 backend/manage.py check && python3 backend/manage.py makemigrations --check --dry-run` -> `0` issues, `No changes detected`.
- **Backend Suite (`accounts core`):** **67/67 passed** in `5.869s` (`0` failures, `0` skipped — includes mocked HTTP 401/402/403/404/408/429/503, missing key, malformed/unapplicable/empty diff, isolated worktree, and GitHub PR 401/403 failure tests).
- **Frontend Tests:** `node --test tests/authValidation.test.mjs tests/scanLifecycle.test.mjs tests/patchWorkflow.test.mjs` -> **17/17 passed** (`0` failures).
- **Frontend Production Build:** `npm run build` (`tsc && vite build`) -> **passed cleanly** (`✓ built in 4.59s`).

## 6. Remaining External Blockers
1. **OpenRouter Account Paid Credits:** Supplied `OPENROUTER_API_KEY` (`is_free_tier: true`) cannot run 2048+ token calls against paid models (`openai/gpt-4o-mini`) until credits are funded; local `.env` uses `$0` free-tier `nvidia/nemotron-3.5-super-vl:free` (which also occasionally exhibits upstream response-format variability on multi-file batches).
2. **GitHub Token (`GITHUB_TOKEN`):** Local `.env` `GITHUB_TOKEN` returns `401 Bad credentials` against `https://api.github.com/user`; live remote GitHub repository branching/PR creation requires replacing `.env` `GITHUB_TOKEN` with a valid PAT having `repo` / `pull_requests` permissions against a real GitHub test repository.
