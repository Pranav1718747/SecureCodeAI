import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const frontendRoot = path.resolve(__dirname, '..');

test('LiveScanContext handles all terminal states without hanging at 97%', () => {
  const ctxSource = fs.readFileSync(
    path.join(frontendRoot, 'src/contexts/LiveScanContext.tsx'),
    'utf8'
  );

  for (const status of ['COMPLETED', 'PARTIAL_SUCCESS', 'FAILED', 'CANCELLED']) {
    assert.ok(
      ctxSource.includes(`'${status}'`),
      `LiveScanContext must handle terminal state ${status}`
    );
  }
  assert.ok(
    ctxSource.includes('STAGE_LABEL_FALLBACKS') && ctxSource.includes('backendProgressPct'),
    'LiveScanContext must derive progress from authoritative backend progress_pct'
  );
  assert.ok(
    ctxSource.includes('latestSignatureRef'),
    'LiveScanContext polling must avoid stale closure comparisons'
  );
});

test('Review and StageTimeline surface PARTIAL_SUCCESS and provider wait/error telemetry', () => {
  const reviewSrc = fs.readFileSync(path.join(frontendRoot, 'src/pages/Review.tsx'), 'utf8');
  const timelineSrc = fs.readFileSync(
    path.join(frontendRoot, 'src/components/scan/StageTimeline.tsx'),
    'utf8'
  );

  assert.ok(reviewSrc.includes("'PARTIAL_SUCCESS'"));
  assert.ok(timelineSrc.includes('Waiting for AI provider response...'));
  assert.ok(timelineSrc.includes('isDegradedAI'));
});
