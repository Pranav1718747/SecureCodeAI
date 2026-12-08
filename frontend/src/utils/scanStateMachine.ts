import type { Scan, ScanStatus, Vulnerability } from '../types/scan';

export const TERMINAL_SCAN_STATUSES: ReadonlySet<string> = new Set<ScanStatus>([
  'COMPLETED',
  'PARTIAL_SUCCESS',
  'FAILED',
  'CANCELLED',
  'ARCHIVED',
]);

export const ACTIVE_SCAN_STATUSES: ReadonlySet<string> = new Set<ScanStatus>([
  'QUEUED',
  'IN_PROGRESS',
]);

const STAGE_PROGRESS_DEFAULTS: Record<string, number> = {
  QUEUED: 0,
  CLONING: 5,
  ANALYZING: 15,
  STATIC_SCANNING: 30,
  FINDINGS_AGGREGATION: 60,
  WORKFLOW_PLANNING: 65,
  AI_ANALYSIS: 65,
  FINALIZING: 98,
  COMPLETED: 100,
  PARTIAL_SUCCESS: 100,
  FAILED: 100,
  CANCELLED: 100,
};

const STAGE_LABEL_MAP: Record<string, string> = {
  QUEUED: 'Queued',
  CLONING: 'Cloning Repository',
  ANALYZING: 'Analyzing File Tree',
  STATIC_SCANNING: 'Static Security Scanning',
  FINDINGS_AGGREGATION: 'Findings Aggregation',
  WORKFLOW_PLANNING: 'Building Workflow Plan',
  AI_ANALYSIS: 'AI Analysis',
  FINALIZING: 'Cleaning Up',
  COMPLETED: 'Cleaning Up',
  PARTIAL_SUCCESS: 'Cleaning Up',
  FAILED: 'AI Analysis',
  CANCELLED: 'Cleaning Up',
};

export const isTerminalScanStatus = (status?: string | null): boolean =>
  Boolean(status && TERMINAL_SCAN_STATUSES.has(status));

export const isActiveScanStatus = (status?: string | null): boolean =>
  Boolean(status && ACTIVE_SCAN_STATUSES.has(status));

export const resolveCanonicalStageLabel = (scan?: Partial<Scan> | null): string => {
  if (!scan) return 'Queued';
  if (scan.stage_label) return scan.stage_label;
  if (scan.current_stage && STAGE_LABEL_MAP[scan.current_stage]) {
    return STAGE_LABEL_MAP[scan.current_stage];
  }
  if (scan.status && STAGE_LABEL_MAP[scan.status]) {
    return STAGE_LABEL_MAP[scan.status];
  }
  return 'Queued';
};

/**
 * Compute authoritative UI progress from backend scan status & stage.
 * Terminal states transition cleanly to 100%; active states use backend progress_pct
 * or bounded stage/file ratio without capping permanently at 97%.
 */
export const deriveScanProgressPct = (scan?: Partial<Scan> | null): number => {
  if (!scan) return 0;
  if (isTerminalScanStatus(scan.status)) return 100;

  if (typeof scan.progress_pct === 'number' && Number.isFinite(scan.progress_pct)) {
    return Math.max(0, Math.min(99, Math.round(scan.progress_pct)));
  }

  const stage = scan.current_stage || scan.status || 'QUEUED';
  if (stage === 'STATIC_SCANNING' && scan.total_files && scan.total_files > 0) {
    const ratio = Math.max(0, Math.min(1, (scan.processed_files || 0) / scan.total_files));
    return Math.round(30 + ratio * 25);
  }
  if (stage === 'AI_ANALYSIS' && scan.total_files && scan.total_files > 0) {
    const ratio = Math.max(0, Math.min(1, (scan.processed_files || 0) / scan.total_files));
    return Math.round(65 + ratio * 30);
  }

  return STAGE_PROGRESS_DEFAULTS[stage] ?? 0;
};

/**
 * Reconcile an incoming scan payload against existing canonical scan state.
 * - Rejects cross-scan overwrites when IDs differ during merge updates.
 * - Prevents stale active/queued responses from overwriting an already terminal scan.
 * - Enforces monotonic progress while active.
 */
export const reconcileScanState = (
  currentScan: Scan | null,
  incoming: Partial<Scan>,
  expectedScanId?: string
): Scan | null => {
  const incomingId = incoming.id || currentScan?.id;
  if (expectedScanId && incomingId && incomingId !== expectedScanId) {
    return currentScan;
  }

  if (!currentScan || (incoming.id && currentScan.id !== incoming.id)) {
    if (!incoming.id || !incoming.status) {
      return currentScan;
    }
    const base = incoming as Scan;
    return {
      ...base,
      progress_pct: deriveScanProgressPct(base),
    };
  }

  // Never allow stale non-terminal status to overwrite a terminal scan state.
  if (isTerminalScanStatus(currentScan.status) && incoming.status && !isTerminalScanStatus(incoming.status)) {
    return currentScan;
  }

  const merged: Scan = {
    ...currentScan,
    ...incoming,
  };

  if (isTerminalScanStatus(merged.status)) {
    merged.progress_pct = 100;
  } else {
    const prevPct = typeof currentScan.progress_pct === 'number' ? currentScan.progress_pct : 0;
    const nextPct = deriveScanProgressPct(merged);
    merged.progress_pct = Math.max(prevPct, nextPct);

    if (typeof currentScan.processed_files === 'number' && typeof merged.processed_files === 'number') {
      merged.processed_files = Math.max(currentScan.processed_files, merged.processed_files);
    }
  }

  return merged;
};

/**
 * Filter fetched findings cleanly so cross-scan findings can never leak into another scan's state.
 */
export const filterFindingsForScan = (
  findings: Vulnerability[],
  scanId: string
): Vulnerability[] => findings.filter((item) => !item.scan || item.scan === scanId);

/**
 * Authoritative navigation & UI view decision:
 * - Never declares completion solely because findings exist while backend status is still active.
 * - Opens Investigation Workspace once backend reaches COMPLETED or PARTIAL_SUCCESS AND final
 *   findings for that exact scanId are synchronized.
 */
export type ScanViewMode = 'loading' | 'live' | 'workspace';

export const resolveScanViewMode = (
  scan: Scan | null,
  routeScanId: string | undefined,
  vulnerabilitiesScanId: string | null
): ScanViewMode => {
  if (!routeScanId || !scan || scan.id !== routeScanId) {
    return 'loading';
  }
  if (isActiveScanStatus(scan.status)) {
    return 'live';
  }
  if ((scan.status === 'COMPLETED' || scan.status === 'PARTIAL_SUCCESS') && vulnerabilitiesScanId !== routeScanId) {
    return 'live';
  }
  return 'workspace';
};
