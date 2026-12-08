# SecureCodeAI Forensic Phase-by-Phase Repair & Acceptance Report

## 1. Execution Boundaries
- **Git Branch:** `local-qa-mission` (`main` untouched; zero pushes to GitHub; zero Render deployments).
- **Secrets:** Strictly redacted across code, logs, tests, and this report; `.env` remains gitignored.
- **Background Daemons:** Redis, Daphne (`127.0.0.1:8000`), Celery (`--pool=solo`), Vite (`127.0.0.1:3000`), bare Git HTTP host (`127.0.0.1:9418`), and headless Chromium CDP (`127.0.0.1:9229`) ran during live acceptance and were cleanly terminated on completion.

## 2. Root Causes of the `2cb13540` 30% Stuck Scan & `"Waiting for files..."` UI
1. **Unreported File Count & Progress During `STATIC_SCANNING` (`backend/core/services/orchestrator.py`, `backend/core/services/state_machine.py`):**
   - `ScanOrchestrationService.execute_scan` ran `file_tree = generate_file_tree(...)` at `ANALYZING` and transitioned to `STATIC_SCANNING` (`progress_pct=30.0`) without setting `total_files`, `processed_files`, or `current_file` (leaving `total_files=0` until `WORKFLOW_PLANNING`), and without rejecting empty (`0` supported file) repositories.
2. **Monolithic Unbounded Static Scanner (`ai/security/detectors.py`, `backend/core/services/scanner.py`):**
   - `FileScannerService` did not check NUL-byte binary files or symlink containment, and allowed arbitrary extensionless files while failing silently on empty repositories.
   - `run_deterministic_static_scan` had no line-length clamping (ReDoS risk on long minified bundles), no per-file progress or heartbeat updates, no subprocess Bandit/Semgrep runner with process-group timeout/cleanup, and no scanner execution telemetry.
3. **Frontend `"Waiting for files..."` & Stage Timeline Mismatch (`CurrentFileCard.tsx`, `LiveScanContext.tsx`, `StageTimeline.tsx`):**
   - `CurrentFileCard.tsx` displayed `"Waiting for files..."` whenever `currentFile` was `null` even after `total_files > 0` were discovered.
   - `LiveScanContext.tsx` did not sync `analysis_metadata.current_file` or `stage_timestamps` across REST polling/reloads.
4. **Premature Heartbeat Race on 45s+ LLM Calls (`backend/core/services/orchestrator.py`):**
   - A uniform `45s` `STALE_HEARTBEAT_SECONDS` caused `ScanViewSet.retrieve` polling to recover `AI_ANALYSIS` prematurely while `OpenRouter` (`LLM_REQUEST_TIMEOUT_SECONDS=60`) was actively completing. Split into `STALE_STATIC_HEARTBEAT_SECONDS = 45` and `STALE_AI_HEARTBEAT_SECONDS = max(90, LLM_REQUEST_TIMEOUT_SECONDS + 35)`.

## 3. Fixes Implemented Across Phases 1–8
- **Phase 1 ([vcs.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/vcs.py)):** Added `TimeoutExpired` handling (`GIT_CLONE_TIMEOUT_SECONDS=60`) and `_inspect_clone()` returning `{checked_out_branch, commit_sha, file_count, dir_count, exit_code, duration_ms}` persisted in `analysis_metadata["clone_telemetry"]`.
- **Phase 2 ([scanner.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/scanner.py)):** Added `generate_file_tree_with_stats()` skipping symlink dirs/files, out-of-root paths, >100KB files, lock/media/unknown extensions, and NUL-byte binaries; empty repos fail explicitly at `ANALYZING`.
- **Phase 3 ([detectors.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/ai/security/detectors.py), [state_machine.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/state_machine.py), [orchestrator.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/orchestrator.py)):** Added ReDoS-safe `MAX_SCAN_LINE_CHARS=2000` bounding, malformed-syntax tracking, bounded `bandit` & `.semgrep.yml`-gated `semgrep` subprocesses via `_run_bounded_scanner_subprocess()` (`start_new_session=True`, `os.killpg` on timeout), per-file `update_static_heartbeat()` (`30% -> 55%`), and full `static_scanners` telemetry persistence.
- **Phases 4–8 & Frontend Progress ([base.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/ai/agents/base.py), [agent.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/ai/patches/agent.py), [patcher.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/patcher.py), [verifier.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/verifier.py), [remediation.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/remediation.py), [views.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/views.py), [LiveScanContext.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/contexts/LiveScanContext.tsx), [CurrentFileCard.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/scan/CurrentFileCard.tsx), [StageTimeline.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/scan/StageTimeline.tsx), [AIPatchTab.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/workspace/tabs/AIPatchTab.tsx), [ValidationTab.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/workspace/tabs/ValidationTab.tsx), [PullRequestTab.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/workspace/tabs/PullRequestTab.tsx), [Review.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/pages/Review.tsx)):** Canonical provider/model resolution, strict schema diagnostics, zero fake fallback patches, isolated temporary worktree patch validation (`git apply --check`, `py_compile`, diff-scoped `bandit`, `.semgrep.yml`-gated `semgrep`, `pytest` when tests exist), `VERIFIED` guard on PR creation, and backend-driven `stage_timestamps`/`current_file` UI sync.

## 4. Independent Phase & Scenario Verification Results
- **Phase 1 (Git Clone):** Cloned `vuln-test-repo.git` (`exit_code=0`, `branch=main`, `commit_sha=2b27e57`, `file_count=4`, `120ms`).
- **Phase 2 (File Tree Discovery):** Tested binary `.py`, symlink `/etc/passwd`, `120KB` `.js` -> `supported_files=3`, `skipped_binary=1`, `skipped_symlinks=1`, `skipped_oversized=1`, `skipped_extension=1`. Zero-supported-files repo transitioned cleanly to `FAILED` (`ai_status=SKIPPED`).
- **Phase 3 (Static Scanning — 6 Scenarios):**
  - Vulnerable Python + malformed `broken.py` + `.tsx` + `50KB` minified `.js`: completed in `0.191s` (`python_ast_and_rules`: 3ms, `bandit`: 187ms, `semgrep`: `SKIPPED`; caught `broken.py` syntax error while preserving its secret finding).
  - 200-file repository: scanned 200/200 files in `0.241s` (and 120-file orchestrated scan in Django test).
  - Subprocess timeout test (`sleep 30`, timeout `1s`): killed cleanly via `killpg` in `1,008ms` (`timed_out=True`, `exit_code=-1`).
  - Stale `STATIC_SCANNING` (30%) worker heartbeat test: recovered deterministically to `FAILED` (`100%`).

## 5. Full Live End-to-End Browser & Celery Evidence
- **OpenRouter Probes:** `GET /auth/key` (`200 OK`, `is_free_tier: true`), `openai/gpt-4o-mini` (`max_tokens=64` -> `200 OK`; `2048` -> `402`), `nvidia/nemotron-3.5-super-vl:free` (`200 OK`, `5503` completion tokens parsed 11 findings live).
- **Live Browser E2E Scan (`39949f12-5b26-4c78-b433-8655b3a58fd7` via Chromium CDP + Daphne + Celery `--pool=solo`):**
  - Live progress screenshot (`live_or_scanning_progress.png` from prior run `c1cd418a`) confirmed real stage transitions (`Cloning Repository 254ms`, `Analyzing File Tree 10ms`), `Scanning 3/3 discovered files...`, `1.0 f/s`, `65%`, `7` live static findings, zero `"Waiting for files..."` stall.
  - Final scan `39949f12`: `CLONING` (`230ms`) -> `ANALYZING` (`8ms`) -> `STATIC_SCANNING` (`240ms`, AST+Bandit persisted **7** findings) -> `AI_ANALYSIS` (`33,698ms`, free Nemotron emitted non-hex UUID `'d4e5f6a7-b8c9-0123-defg-456789012345'` caught honestly as `MALFORMED_RESPONSE` -> `PARTIAL_SUCCESS`/`DEGRADED` retaining all 7 deterministic findings; prior scan `867ff09a` also completed full `COMPLETED`/`COMPLETED` with 8 findings and 5,223 tokens).
  - **Live AI Patch (`aa230be03cb344eaa91a82f7a2f5c534`, `POST /api/v1/patches/generate/` -> `201`):** Produced valid `sqlite3` `?` parameterized diff updating both `query` and `cur.execute(query, (username,))`.
  - **Isolated Worktree Validation + Re-run:** `Patch.status = VERIFIED`, branch `securecode/fix-39949f12-9dd35577`, commit `af2f05a` (`git apply`, `py_compile`, `bandit` `exit 0`; `semgrep` & `pytest` strictly `NOT_RUN`), `VerificationRun` rows persisted cleanly.
  - **PR Attempt & Reload Persistence:** Real read-only HTTP push error surfaced without fabricating a PR URL; `Back to Patch` worked; page reload preserved explorer, selection, and `Patch Ready`; browser `CONSOLE ERRORS: []`.

## 6. Final Automated Verification Counts (After All Edits)
- `python3 backend/manage.py check && python3 backend/manage.py makemigrations --check --dry-run`: `0` issues, `No changes detected`.
- `python3 backend/manage.py test accounts core -v 2`: **71/71 passed** (`0` failures, `0` skipped).
- `node --test tests/authValidation.test.mjs tests/scanLifecycle.test.mjs tests/patchWorkflow.test.mjs`: **17/17 passed** (`0` failures).
- `npm run build` (`tsc && vite build`): **passed** (`✓ built in 4.57s`).

## 7. Remaining External Blockers
1. **OpenRouter Credits:** Local `.env` key is `is_free_tier: true`; paid models such as `openai/gpt-4o-mini` require OpenRouter account credits for 2048+ token calls.
2. **GitHub Token:** Local `.env` `GITHUB_TOKEN` returns `401 Bad credentials` on `https://api.github.com/user`; opening a real remote GitHub PR requires a valid PAT with `repo`/`pull_requests` scopes and a GitHub repository remote.


---

## OpenRouter Quota, Token Budget & LLM Provider Architecture (2026-12-09)

- **Branch:** `local-qa-mission` (local only, zero pushes, zero Render deploys)
- **Quota Root Cause:** `GET https://openrouter.ai/api/v1/key` confirmed `is_free_tier: true`, `limit_remaining: null`, `free_model_daily_requests: {used: 22, limit: 50, remaining: 28}`. Paid `openai/gpt-4o-mini` failed with HTTP 402 when requesting `2048` output tokens against ~285 affordable paid tokens.
- **Architectural Fix:**
  - Created `ai/agents/budget.py` (`resolve_agent_config`, `evaluate_token_budget`, `fetch_openrouter_key_budget`, `fetch_openrouter_model_info`) supporting per-agent overrides (`SECURITY_AGENT_*`, `PATCH_AGENT_*`, `CRITIC_AGENT_*`), pre-flight token budget checks, and refusing `<512`-token patch generation with `INSUFFICIENT_QUOTA`.
  - Wired `ai/agents/budget.py` into `ai/agents/base.py` (`BaseAgent`), including `error.metadata.limit_source` / `remedy_hint` extraction and `openrouter_in_flight_budget` 402 retry policy.
  - Optimized `ai/patches/agent.py` prompt and tightened `backend/core/services/patcher.py` context window (`+/- 45` lines), forwarding structured quota metadata through `PatchGenerationError` and `backend/core/views.py` (`PatchViewSet.generate`).
  - Updated `frontend/src/components/workspace/tabs/AIPatchTab.tsx` to render `"AI Provider Quota Insufficient"` with agent, model, required/available output budget, category, and remediation.
- **Verification:**
  - Real OpenRouter API tests: `nvidia/nemotron-3.5-super-vl:free` (`diff_len=289`) and `openrouter/free` (`diff_len=290`) succeeded with real `PatchAgent` diff generation.
  - Backend tests: `python3 backend/manage.py test accounts core -v 2` -> `76` tests passed (`OK`).


### Final Acceptance Verification (2026-12-09)
- **Token Budget & Error Classification (11 scenarios verified):**
  - `1_above`: `PROCEED 1024`, `2_below`: `REDUCE_MAX_TOKENS 749`, `3_lt512`: `INSUFFICIENT_QUOTA 256`, `4_small` (`min_required_output_tokens=256`): `REDUCE_MAX_TOKENS 299`, `5_large`: `PROCEED 16384`, `6_large_in`: `PROCEED 100000`, `7_missing`: `PROCEED 1024`, `8_404`: `MODEL_NOT_FOUND False`, `9_402_cred`: `INSUFFICIENT_QUOTA False`, `10_402_inf`: `INSUFFICIENT_QUOTA True`, `11_429`: `RATE_LIMIT True`.
- **Browser / Live E2E Note:**
  - Chrome Remote Debugging (`DevToolsActivePort` ENOENT) and Playwright were unavailable in this environment, so live Chromium UI execution could not be completed.
  - All backend unit/integration tests (`76` passed), real OpenRouter API `PatchAgent` calls (`nvidia/nemotron-3.5-super-vl:free`, `openrouter/free`), and frontend production build (`vite build`) passed.


### Blocker Resolution & Live Browser Acceptance Update (2026-12-09)
- **QA Environment:**
  - Port `8000` is occupied by an unrelated `uvicorn` process (`PID 3314`).
  - Started Django on `127.0.0.1:8001` (`LOGIN_STATUS:405` on `/api/auth/login/`), Celery worker (`redis://localhost:6379/1`, `PONG`), and Vite on `http://localhost:5173`.
- **Browser Automation:**
  - Installed `playwright` (`1.65.3`) and Chromium Headless Shell (`v1255`) in the local Python environment.
  - Playwright Chromium successfully loaded `http://localhost:5173/login` (`SecureCodeAI - AI Security Engineer Platform`).
  - **Remaining Blocker:** The frontend continued sending auth requests to `http://127.0.0.1:8000/api` (`401 /api/auth/me`, `404 /api/auth/token/refresh/`) instead of `127.0.0.1:8001/api`, so live browser login/scan/patch E2E could not complete.
- **Token-Budget Context-Window Fix:**
  - Updated `ai/agents/budget.py` to enforce `model_info.context_length`: prompts leaving fewer than `min_required_output_tokens` in the context window now return `INSUFFICIENT_QUOTA` instead of `PROCEED`.
