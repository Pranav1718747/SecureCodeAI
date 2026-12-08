import test, { after } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import esbuild from 'esbuild';
import rtkPkg from '@reduxjs/toolkit';
const { configureStore } = rtkPkg;

const require = createRequire(import.meta.url);
const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const frontendRoot = path.resolve(__dirname, '..');

// Provide minimal browser globals for Redux scanSlice persistence helpers in Node test runtime
const sessionMap = new Map();
globalThis.sessionStorage = {
  getItem: (k) => (sessionMap.has(k) ? sessionMap.get(k) : null),
  setItem: (k, v) => sessionMap.set(k, String(v)),
  removeItem: (k) => sessionMap.delete(k),
  clear: () => sessionMap.clear(),
};
globalThis.localStorage = {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
  clear: () => {},
};

const tempBuiltFiles = [];
after(() => {
  for (const f of tempBuiltFiles) {
    try {
      fs.unlinkSync(f);
    } catch {
      // ignore cleanup error
    }
  }
});

const loadTsBundled = async (relPath) => {
  const fullPath = path.join(frontendRoot, relPath);
  const outFile = path.join(
    __dirname,
    `.tmp-${path.basename(relPath, '.ts')}-${process.pid}.cjs`
  );
  tempBuiltFiles.push(outFile);
  await esbuild.build({
    entryPoints: [fullPath],
    bundle: true,
    write: true,
    outfile: outFile,
    format: 'cjs',
    platform: 'node',
    external: ['@reduxjs/toolkit', 'axios'],
    define: {
      'import.meta.env.DEV': 'false',
      'import.meta.env.VITE_API_BASE_URL': '"http://127.0.0.1:8000"',
    },
  });
  return require(outFile);
};

const sm = await loadTsBundled('src/utils/scanStateMachine.ts');
const sliceMod = await loadTsBundled('src/store/scanSlice.ts');

const makeScan = (overrides = {}) => ({
  id: 'ac6b92b9-1111-2222-3333-444455556666',
  repository: 'repo-1',
  branch_name: 'main',
  commit_hash: null,
  status: 'QUEUED',
  current_stage: 'QUEUED',
  stage_label: 'Queued',
  progress_pct: 0,
  processed_files: 0,
  total_files: 10,
  ai_status: 'PENDING',
  total_vulnerabilities: 0,
  trigger_source: 'MANUAL',
  started_at: null,
  completed_at: null,
  created_at: '2026-12-08T09:00:00Z',
  ...overrides,
});

const makeVuln = (id, scanId) => ({
  id,
  scan: scanId,
  cwe_id: 'CWE-798',
  owasp_category: 'A07:2021',
  title: 'Hardcoded Credentials',
  description: 'Exposed secret',
  severity: 'CRITICAL',
  confidence_score: 0.95,
  file_path: 'config.py',
  line_start: 10,
  line_end: 10,
  snippet: 'SECRET = "***REDACTED***"',
  is_false_positive: false,
  created_at: '2026-12-08T09:01:00Z',
});

test('TEST A: Normal successful scan progresses to 100% and opens Investigation Workspace', () => {
  const scanId = 'ac6b92b9-1111-2222-3333-444455556666';
  const store = configureStore({ reducer: { scans: sliceMod.default } });

  store.dispatch(sliceMod.setActiveScan(makeScan({ id: scanId, status: 'IN_PROGRESS', current_stage: 'AI_ANALYSIS', progress_pct: 80, processed_files: 5, total_files: 10 })));
  assert.equal(sm.resolveScanViewMode(store.getState().scans.activeScan, scanId, null), 'live');
  assert.equal(sm.deriveScanProgressPct(store.getState().scans.activeScan), 80);

  // Findings synced for scanId + COMPLETED status updated
  store.dispatch({
    type: sliceMod.fetchVulnerabilities.fulfilled.type,
    payload: { scanId, results: [makeVuln('v-1', scanId)] },
  });
  store.dispatch(
    sliceMod.updateActiveScan(
      makeScan({
        id: scanId,
        status: 'COMPLETED',
        current_stage: 'COMPLETED',
        stage_label: 'Completed',
        progress_pct: 100,
        ai_status: 'COMPLETED',
        total_vulnerabilities: 1,
      })
    )
  );

  const state = store.getState().scans;
  assert.equal(state.activeScan.status, 'COMPLETED');
  assert.equal(state.activeScan.progress_pct, 100);
  assert.equal(sm.resolveScanViewMode(state.activeScan, scanId, state.vulnerabilitiesScanId), 'workspace');
});

test('TEST B: Stale IN_PROGRESS / 97% API responses cannot overwrite COMPLETED terminal state', () => {
  const scanId = 'ac6b92b9-1111-2222-3333-444455556666';
  const store = configureStore({ reducer: { scans: sliceMod.default } });

  store.dispatch(
    sliceMod.setActiveScan(
      makeScan({ id: scanId, status: 'COMPLETED', current_stage: 'COMPLETED', progress_pct: 100 })
    )
  );
  // Delayed stale IN_PROGRESS 97% payload arrives after completion
  store.dispatch(
    sliceMod.updateActiveScan(
      makeScan({ id: scanId, status: 'IN_PROGRESS', current_stage: 'AI_ANALYSIS', progress_pct: 97 })
    )
  );
  store.dispatch({
    type: sliceMod.fetchScanDetail.fulfilled.type,
    payload: makeScan({ id: scanId, status: 'IN_PROGRESS', current_stage: 'AI_ANALYSIS', progress_pct: 97 }),
  });

  const active = store.getState().scans.activeScan;
  assert.equal(active.status, 'COMPLETED');
  assert.equal(active.progress_pct, 100);
});

test('TEST C: Refresh during AI Analysis restores scanId tracking and continues monitoring', () => {
  const scanId = 'ac6b92b9-1111-2222-3333-444455556666';
  const store = configureStore({ reducer: { scans: sliceMod.default } });

  store.dispatch(sliceMod.setActiveScanId(scanId));
  assert.equal(sessionMap.get('scai_last_active_scan_id'), scanId);

  store.dispatch({
    type: sliceMod.fetchScanDetail.fulfilled.type,
    payload: makeScan({ id: scanId, status: 'IN_PROGRESS', current_stage: 'AI_ANALYSIS', progress_pct: 85 }),
  });
  assert.equal(sm.resolveScanViewMode(store.getState().scans.activeScan, scanId, null), 'live');
});

test('TEST D: Results available early do not falsely trigger workspace while status is still IN_PROGRESS', () => {
  const scanId = 'ac6b92b9-1111-2222-3333-444455556666';
  const store = configureStore({ reducer: { scans: sliceMod.default } });

  store.dispatch(
    sliceMod.setActiveScan(
      makeScan({ id: scanId, status: 'IN_PROGRESS', current_stage: 'AI_ANALYSIS', progress_pct: 88 })
    )
  );
  store.dispatch({
    type: sliceMod.fetchVulnerabilities.fulfilled.type,
    payload: { scanId, results: [makeVuln('v-1', scanId)] },
  });

  const state = store.getState().scans;
  assert.equal(state.vulnerabilities.length, 1);
  assert.equal(sm.resolveScanViewMode(state.activeScan, scanId, state.vulnerabilitiesScanId), 'live');
});

test('TEST E: Partial success preserves deterministic findings and opens Investigation Workspace', () => {
  const scanId = 'ac6b92b9-1111-2222-3333-444455556666';
  const store = configureStore({ reducer: { scans: sliceMod.default } });

  store.dispatch(sliceMod.setActiveScanId(scanId));
  store.dispatch({
    type: sliceMod.fetchScanDetail.fulfilled.type,
    payload: makeScan({
      id: scanId,
      status: 'PARTIAL_SUCCESS',
      current_stage: 'PARTIAL_SUCCESS',
      ai_status: 'DEGRADED',
      ai_error: 'RATE_LIMIT',
      progress_pct: 100,
      total_vulnerabilities: 2,
    }),
  });
  store.dispatch({
    type: sliceMod.fetchVulnerabilities.fulfilled.type,
    payload: { scanId, results: [makeVuln('v-1', scanId), makeVuln('v-2', scanId)] },
  });

  const state = store.getState().scans;
  assert.equal(sm.deriveScanProgressPct(state.activeScan), 100);
  assert.equal(sm.resolveScanViewMode(state.activeScan, scanId, state.vulnerabilitiesScanId), 'workspace');
});

test('TEST F: Failed scan reaches 100% finalized state, never sticks at 97%, and exits live view', () => {
  const scanId = 'ac6b92b9-1111-2222-3333-444455556666';
  const store = configureStore({ reducer: { scans: sliceMod.default } });

  store.dispatch(
    sliceMod.setActiveScan(
      makeScan({
        id: scanId,
        status: 'FAILED',
        current_stage: 'FAILED',
        progress_pct: 97, // verify deriveScanProgressPct overrides stale 97 on FAILED
        error_message: 'INVALID_API_KEY',
      })
    )
  );
  const state = store.getState().scans;
  assert.equal(sm.deriveScanProgressPct(state.activeScan), 100);
  assert.equal(sm.resolveScanViewMode(state.activeScan, scanId, null), 'workspace');
});

test('TEST G & H: LiveScanContext enforces single polling loop, AbortController cleanup, and visibility reconciliation', () => {
  const ctxSource = fs.readFileSync(
    path.join(frontendRoot, 'src/contexts/LiveScanContext.tsx'),
    'utf8'
  );
  const repoSource = fs.readFileSync(
    path.join(frontendRoot, 'src/pages/Repository.tsx'),
    'utf8'
  );

  assert.ok(ctxSource.includes('pollInFlight'));
  assert.ok(ctxSource.includes('new AbortController()'));
  assert.ok(ctxSource.includes('pollController?.abort()'));
  assert.ok(ctxSource.includes('requestSeqRef'));
  assert.ok(ctxSource.includes('visibilitychange'));
  assert.ok(ctxSource.includes('finalizeTerminalScan'));

  // Repository polling depends on boolean [id, hasActiveScans] rather than unstable [id, scans] array
  assert.ok(repoSource.includes('[id, hasActiveScans]'));
});

test('TEST I: Cross-scan responses cannot leak or overwrite another scan', () => {
  const scanA = 'aaaa0000-0000-0000-0000-000000000001';
  const scanB = 'bbbb0000-0000-0000-0000-000000000002';
  const store = configureStore({ reducer: { scans: sliceMod.default } });

  store.dispatch(sliceMod.setActiveScan(makeScan({ id: scanB, status: 'IN_PROGRESS', progress_pct: 40 })));

  // Out-of-order responses for scanA must be ignored while activeScanId === scanB
  store.dispatch(sliceMod.updateActiveScan(makeScan({ id: scanA, status: 'COMPLETED', progress_pct: 100 })));
  store.dispatch({
    type: sliceMod.fetchScanDetail.fulfilled.type,
    payload: makeScan({ id: scanA, status: 'COMPLETED', progress_pct: 100 }),
  });
  store.dispatch({
    type: sliceMod.fetchVulnerabilities.fulfilled.type,
    payload: { scanId: scanA, results: [makeVuln('v-a', scanA)] },
  });

  const state = store.getState().scans;
  assert.equal(state.activeScan.id, scanB);
  assert.equal(state.activeScan.status, 'IN_PROGRESS');
  assert.equal(state.vulnerabilities.length, 0);
  assert.equal(sm.resolveScanViewMode(state.activeScan, scanB, state.vulnerabilitiesScanId), 'live');
});
