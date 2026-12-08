# SecureCodeAI Local Autonomous Acceptance Report

## 1. Starting Git State & Branch Scope
- **Original Branch:** `main` (`fff20d9`, with `origin/main` at `c006324`; zero remote divergence ahead of local `main`).
- **Isolated Testing Branch:** `local-qa-mission` (preserving all existing work on `main` untouched; zero pushes to GitHub, zero Render deployments, zero production DB/env edits).

## 2. Local Environment & OpenRouter Key Assessment
- **Runtime Versions:** Python `3.14.0`, Node.js `v22.20.0`, Redis running locally (`PONG`), PostgreSQL 18 installed locally.
- **Dedicated Disposable Test DB:** Isolated SQLite database (`<scratch>/local_qa.sqlite3`) via `DATABASE_URL` so existing `backend/db.sqlite3` and Render databases remained untouched.
- **Provider Configuration (`.env`, gitignored & never committed):**
  - `LLM_PROVIDER=openrouter`
  - `OPENROUTER_API_KEY` present (`len: 73`, masked cleanly; zero secret leakage across files, logs, or API responses).
  - Live `GET https://openrouter.ai/api/v1/auth/key` check (`200 OK`) revealed the configured key is **`is_free_tier: true`** (`free_model_daily_requests: 50`, minimal remaining paid credits ~290 tokens):
    - Minimal completion to `openai/gpt-4o-mini` (`max_tokens=32`) returned **HTTP 200 OK** (`1340 ms`, valid JSON `{"ok": true}`), proving OpenRouter DNS, TLS, and authentication work.
    - Full-agent invocation to `openai/gpt-4o-mini` at `max_tokens=2048` returned **HTTP 402 Payment Required** (`"You requested up to 2048 tokens, but can only afford 290"`).
  - Live model discovery (`GET https://openrouter.ai/api/v1/models`) & live schema check identified **`nvidia/nemotron-3.5-super-vl:free`** as a `$0` free-tier structured-JSON model passing `SecurityAnalysisResult` cleanly (`OPENROUTER_MODEL=nvidia/nemotron-3.5-super-vl:free` set in local `.env` for free-tier acceptance testing).

## 3. Local Services Started & Stopped Cleanly
All 5 local processes ran concurrently during end-to-end verification and were stopped cleanly at completion:
1. Redis broker & WebSocket Channels layer (`redis://localhost:6379/1`, `/2`, `/0`)
2. Daphne ASGI HTTP/WebSocket server (`http://127.0.0.1:8000`)
3. Separate Celery solo worker (`celery -A config worker -l INFO --pool=solo --without-gossip --without-mingle --without-heartbeat`)
4. Vite React/TypeScript frontend dev server (`http://127.0.0.1:3000`)
5. Local bare Git HTTP host (`http://127.0.0.1:9418/local-qa/vuln-test-repo.git`)

## 4. Architecture & Additional Defects Discovered During Live OpenRouter Testing
In addition to the 7 defects fixed during the initial local QA mission (`ScanViewSet` polling `429`, shallow clone failure on dumb HTTP remotes, fake dashboard/repo stats, GitHub `401` JWT refresh loop, AI patch `undefined` fallback, validation default-to-true bug, Daphne `load_dotenv`), live end-to-end OpenRouter execution uncovered **7 more root-cause bugs**:
1. **Free-Tier Reasoning Token Truncation (`MALFORMED_RESPONSE`):** `:free` OpenRouter reasoning models consumed ~3,700–5,000 internal reasoning tokens before emitting JSON, truncating `SecurityAnalysisResult` batches when capped at `max_tokens=6144`.
2. **Pydantic `ValidationError` Misclassified as `MISSING_API_KEY`:** In `ai/agents/base.py`, `ValidationError` (a `ValueError` subclass whose messages include `"missing"`) matched the `MISSING_API_KEY` rule before reaching the `MALFORMED_RESPONSE` check.
3. **`HTTP 408 TIMEOUT` & `"No endpoints found"` `HTTP 404` Misclassification:** `408` was missing from `_RETRYABLE_STATUS_CODES`, and OpenRouter `404` `"No endpoints found for ..."` fell through to `RESOURCE_NOT_FOUND` instead of `MODEL_NOT_FOUND`. Also added `403 ACCESS_DENIED` classification and surfaced OpenRouter's message detail on `402`.
4. **Hardcoded `llama-3.3-70b-versatile` & Always-Visible `FALLBACK SECURE FIX` UI Bug:** `AIPatchTab.tsx` hardcoded `AI Model: llama-3.3-70b-versatile` instead of displaying `metadata.model_id`, and rendered the `FALLBACK SECURE FIX` card even on successful live OpenRouter patches; `PatchViewSet.generate` & `patchService.ts` also omitted `metadata` in generation responses.
5. **Reload Patch Filtering & Selection Persistence:** `PatchViewSet.get_queryset()` did not filter by `scan_id`, and `Review.tsx` lost `selectedVuln` across page reload.
6. **`GitPatchService` Ignored `vulnerability.code_context`:** For Git-cloned repositories (without a `ZipUpload`), `GitPatchService.generate_patch()` fell back directly to the single-line `vulnerability.snippet` instead of `vulnerability.code_context`, causing context-blind patches (e.g., `%s` instead of `sqlite3` `?` and missing coupled `cur.execute(...)` calls).
7. **LLM Hunk Header Count Mismatches Breaking `git apply`:** LLM-generated unified diffs occasionally had inaccurate `@@ -a,b +c,d @@` counts (`error: corrupt patch`), and `ast.parse(response.patch)` failed on indented block patches before dedenting.

## 5. Files Modified in This Phase
- [ai/agents/base.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/ai/agents/base.py): Added OpenRouter `:free` reasoning effort bound (`"effort": "low"`) & token floor (`max(self.max_tokens, 16384)`), `LLM_MAX_TOKENS` override, `ValidationError` -> `MALFORMED_RESPONSE` ordering fix, `403 ACCESS_DENIED`, `408` retryable `TIMEOUT`, `"No endpoints found"` -> `MODEL_NOT_FOUND`, and `finish_reason` logging on empty completions.
- [ai/security/agent.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/ai/security/agent.py): Added `"ACCESS_DENIED"` to `STOP_REMAINING_LLM_CODES`.
- [ai/patches/agent.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/ai/patches/agent.py): Updated prompt instructions for context-matched DB placeholders, coupled call updates, and accurate unified diff context/hunks.
- [backend/core/services/patcher.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/services/patcher.py): Added `vulnerability.code_context` fallback prior to `snippet`, `_normalize_unified_diff()` hunk-count normalizer for `git apply`, and `textwrap.dedent()` prior to AST/Bandit checks.
- [backend/core/views.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/views.py): Added `scan_id`/`vulnerability_id` filtering in `PatchViewSet.get_queryset()` and forwarded `metadata` in `PatchViewSet.generate()`.
- [backend/core/tests.py](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/backend/core/tests.py): Added `test_openrouter_all_error_paths_and_malformed_outputs` covering missing key, `401`, `402`, `403`, `404`, `408`, `429`, `503`, malformed/schema-invalid outputs, and diff hunk normalization.
- [frontend/src/components/workspace/tabs/AIPatchTab.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/components/workspace/tabs/AIPatchTab.tsx): Fixed model display (`metadata.model_id`) and gated `FALLBACK SECURE FIX` strictly on `isFallback`.
- [frontend/src/pages/Review.tsx](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/pages/Review.tsx), [frontend/src/services/patchService.ts](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/services/patchService.ts), [frontend/src/types/scan.ts](file:///Users/pranav1718/Big%20One/pranav/SecureCode-AI/frontend/src/types/scan.ts): Filtered `getPatches` by `scan_id`, forwarded `metadata`, and persisted `selectedVuln` in `sessionStorage` across reloads.

## 6. Live OpenRouter Execution Evidence (No Mocks Used)
1. **Live Connectivity & Key Tier Probe:**
   - `POST https://openrouter.ai/api/v1/chat/completions` (`openai/gpt-4o-mini`, `max_tokens=32`) -> `HTTP 200 OK` (`1340 ms`).
   - `GET https://openrouter.ai/api/v1/auth/key` -> `HTTP 200 OK` (`is_free_tier: true`).
2. **Live Full-Stack LangGraph Scan via Celery + Chromium UI (`scanId: 867ff09a-3eab-40b2-9bb0-f22a5d0927c7`):**
   - Cloned `http://127.0.0.1:9418/local-qa/vuln-test-repo.git`, ran static detectors (5 findings), invoked live OpenRouter (`nvidia/nemotron-3.5-super-vl:free`), parsed & validated `SecurityAnalysisResult` (`ai_batches_completed=1`, `ai_batches_failed=0`, `ai_tokens_used=5223`, `deduplicated_findings_removed=3`), and reached **`status=COMPLETED`, `ai_status=COMPLETED`** with **8 persisted vulnerabilities** across `app.py`, `settings.py`, and `Dockerfile` (53,891 ms total, zero error/partial banners).
3. **Live AI Patch Generation & Validation:**
   - **Verified SQL Injection Patch (`99444f25-08e6-4d51-838f-c3c945c08908`, `POST /api/v1/patches/generate/` -> `201 Created`, 63,020 ms, `4242` completion tokens):** Parameterized SQL query with `syntax_passed=True`, `bandit_passed=True`, `semgrep_passed=None`, `compilation_passed=None`, `validation.status="VERIFIED"`. Validation tab rendered `"Patch Verified Safe"` alongside `"Not Run"` for unexecuted Semgrep.
   - **Strict Bandit-Rejected OS Command Injection Patch (`1581311b-a7df-407a-abab-8ee1f37b1077`, 36,017 ms):** Used full `code_context` + normalized unified diff; Bandit flagged `subprocess.check_output` partial path (`B603`/`B607`) -> strictly persisted `bandit_passed=False`, `validation.status="FAILED"`, `Patch.status="REJECTED"`.
4. **Disposable Local Git Apply & Commit Verification:**
   - Applied live patch `1581311b-...` via `git apply` onto a temporary clone of `vuln-test-repo.git` on branch `securecode-ai-fix-live` -> `git apply` exit code `0`, `ast.parse(app.py)` passed, `CommitService.create_commit` succeeded (`eaf6899`), temp clone removed cleanly.
5. **Browser Persistence & UI Regression Checks (Headless Chromium CDP):**
   - Zero console errors (`CONSOLE ERRORS: []`), Scan & SQL Injection selection & `Patch Ready` preserved across `Page.reload` (verified via CDP DOM inspection and `live_or_reloaded.png`), stale `llama-3.3-70b-versatile` and false `FALLBACK SECURE FIX` removed (`live_or_ai_patch_fixed.png`).

## 7. Automated Test & Build Results (After Final Edit)
- **Django Check & Migrations:** `python3 backend/manage.py check && python3 backend/manage.py makemigrations --check --dry-run` — passed cleanly (`0` issues, `No changes detected`).
- **Backend Test Suite (`accounts core`):** **65/65 tests passed** in `4.856s` (`0` failures, `0` skipped) — includes mocked error-path tests in `OpenRouterMigrationTestCase.test_openrouter_all_error_paths_and_malformed_outputs` (missing key, `401`, `402`, `403`, `404`, `408`, `429`, `503`, malformed JSON, schema violations, diff hunk normalization) and `DefectRegressionTestCase`.
- **Frontend Test Suite:** `node --test tests/authValidation.test.mjs tests/scanLifecycle.test.mjs tests/patchWorkflow.test.mjs` — **17/17 tests passed** (`0` failures).
- **Frontend Production Build:** `npm run build` (`tsc && vite build`) — passed cleanly (`✓ built in 4.30s`).

## Final OpenRouter Acceptance Scorecard

| Verification Requirement | Status | Scope & Notes |
|---|---|---|
| OpenRouter Connectivity & Auth | PASS | Live `POST /chat/completions` (`200 OK`) & `GET /auth/key` (`200 OK`) |
| Primary Provider Routing (No Silent Groq Fallback) | PASS | Verified `ai_provider=openrouter` live + asserted `_groq_client is None` in unit tests |
| Default `openai/gpt-4o-mini` Credit Behavior | VERIFIED | Key has ~290 paid tokens (`is_free_tier: true`): small prompt `200`, `2048`-token prompt returns `402`; switched local `.env` to free model for E2E |
| Strict Structured JSON (`SecurityAnalysisResult`) | PASS | Live `COMPLETED` scan (`nvidia/nemotron-3.5-super-vl:free`) + strict `MALFORMED_RESPONSE` unit tests |
| LangGraph Scan & Celery Execution | PASS | Live `execute_langgraph_scan` via Redis -> Celery `--pool=solo` (`867ff09a...`, 8 findings) |
| Live `PatchAgent` & Validation Integrity | PASS | Live `VERIFIED` SQLi patch + strict `REJECTED` Bandit failure; no fabricated validation flags |
| Local Git Diff Apply & Commit | PASS | Disposable clone `git apply` (`rc=0`), `ast.parse`, & `CommitService.create_commit` (`eaf6899`) |
| Headless Chromium UI & Reload Persistence | PASS | Zero console errors; Workspace, Diff, Validation & reload state verified cleanly |
| Mocked Error-Path & Schema Regression Suite | PASS | 65/65 backend tests + 17/17 frontend tests + `tsc && vite build` green |
| Production / Remote / Git Boundaries Preserved | PASS | Local branch `local-qa-mission` only; `.env` untracked; zero pushes or Render deploys |
