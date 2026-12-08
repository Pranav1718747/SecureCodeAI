import { createContext, useContext, useState, useEffect, ReactNode, useRef } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { AppDispatch, RootState } from '../store';
import {
  updateActiveScan,
  appendVulnerabilities,
  fetchVulnerabilities,
} from '../store/scanSlice';
import { scanService } from '../services/scanService';
import { Scan, Vulnerability } from '../types/scan';
import {
  deriveScanProgressPct,
  filterFindingsForScan,
  isActiveScanStatus,
  isTerminalScanStatus,
  resolveCanonicalStageLabel,
} from '../utils/scanStateMachine';
import { logScanDiagnostic } from '../utils/scanDiagnostics';

export interface ProgressState {
  processed_files: number;
  total_files: number;
}

export interface LiveScanContextType {
  scanId: string;
  isLive: boolean;
  status: string;
  stage: string;
  progress: ProgressState;
  overallProgressPct: number;
  elapsedSeconds: number;
  etaSeconds: number;
  filesPerSecond: number;
  currentFile: string | null;
  currentFolder: string;
  currentScanner: string;
  aiStatus: string;
  stageTimestamps?: Record<string, { label?: string; started_at?: string; completed_at?: string; duration_ms?: number; status?: string }>;
  errorMessage: string | null;
  wsConnected: boolean;
  vulnerabilities: Vulnerability[];
}

const POLL_INTERVAL_MS = 2500;
const MAX_STALE_POLL_SECONDS = 180;

const LiveScanContext = createContext<LiveScanContextType | null>(null);

export const useLiveScan = () => {
  const context = useContext(LiveScanContext);
  if (!context) throw new Error('useLiveScan must be used within LiveScanProvider');
  return context;
};

export const LiveScanProvider = ({ scanId, children }: { scanId: string; children: ReactNode }) => {
  const dispatch = useDispatch<AppDispatch>();
  const scan = useSelector((state: RootState) => state.scans.activeScan);
  const vulnerabilities = useSelector((state: RootState) => state.scans.vulnerabilities);

  const canonicalScan = scan && scan.id === scanId ? scan : null;
  const [stage, setStage] = useState<string>(() => resolveCanonicalStageLabel(canonicalScan));
  const [progress, setProgress] = useState<ProgressState>({
    processed_files: canonicalScan?.processed_files || 0,
    total_files: canonicalScan?.total_files || 0,
  });
  const [backendProgressPct, setBackendProgressPct] = useState<number>(() =>
    deriveScanProgressPct(canonicalScan)
  );
  const [currentFile, setCurrentFile] = useState<string | null>(null);
  const [currentScanner, setCurrentScanner] = useState<string>(() =>
    resolveCanonicalStageLabel(canonicalScan)
  );
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [wsConnected, setWsConnected] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const lastActivityRef = useRef<number>(Date.now());
  const latestSignatureRef = useRef<string>('');
  const latestScanRef = useRef<Scan | null>(canonicalScan);
  const finalizingRef = useRef<boolean>(false);
  const requestSeqRef = useRef<number>(0);

  latestScanRef.current = canonicalScan;

  const scanStatus = canonicalScan?.status || 'UNKNOWN';
  const isLive = isActiveScanStatus(scanStatus);
  const aiStatus = canonicalScan?.ai_status || 'PENDING';
  const errorMessage = localError || canonicalScan?.error_message || canonicalScan?.ai_error || null;

  // Reset local view state cleanly whenever navigating to a different scanId
  useEffect(() => {
    finalizingRef.current = false;
    latestSignatureRef.current = '';
    lastActivityRef.current = Date.now();
    setLocalError(null);
    setCurrentFile(null);
    setStage(resolveCanonicalStageLabel(canonicalScan));
    setCurrentScanner(resolveCanonicalStageLabel(canonicalScan));
    setBackendProgressPct(deriveScanProgressPct(canonicalScan));
    setProgress({
      processed_files: canonicalScan?.processed_files || 0,
      total_files: canonicalScan?.total_files || 0,
    });
  }, [scanId]);

  // Synchronize context state whenever canonical Redux scan updates
  useEffect(() => {
    if (!canonicalScan) return;

    const label = resolveCanonicalStageLabel(canonicalScan);
    const derivedPct = deriveScanProgressPct(canonicalScan);

    if (isTerminalScanStatus(canonicalScan.status)) {
      setBackendProgressPct(100);
      setStage(
        canonicalScan.status === 'FAILED' && canonicalScan.current_stage === 'AI_ANALYSIS'
          ? 'AI Analysis'
          : 'Cleaning Up'
      );
    } else {
      setBackendProgressPct((prev) => Math.max(prev, derivedPct));
      setStage(label);
    }

    if (typeof canonicalScan.total_files === 'number' && canonicalScan.total_files > 0) {
      setProgress({
        processed_files: canonicalScan.processed_files || 0,
        total_files: canonicalScan.total_files,
      });
    }

    const metaFile = canonicalScan.analysis_metadata?.current_file;
    if (metaFile) {
      setCurrentFile(metaFile);
    } else if (
      canonicalScan.current_stage === 'FINDINGS_AGGREGATION' ||
      isTerminalScanStatus(canonicalScan.status)
    ) {
      setCurrentFile(null);
    }

    if (canonicalScan.current_stage === 'AI_ANALYSIS' && canonicalScan.ai_status === 'RUNNING') {
      setCurrentScanner('Waiting for AI provider response...');
    } else if (label && canonicalScan.status === 'IN_PROGRESS') {
      setCurrentScanner(label);
    }
  }, [canonicalScan]);

  // Elapsed timer synchronized to backend started_at/created_at
  useEffect(() => {
    if (!isLive) {
      if (timerRef.current) clearInterval(timerRef.current);
      if (canonicalScan?.started_at && canonicalScan?.completed_at) {
        const diff = Math.max(
          0,
          Math.floor(
            (new Date(canonicalScan.completed_at).getTime() -
              new Date(canonicalScan.started_at).getTime()) /
              1000
          )
        );
        setElapsedSeconds(diff);
      }
      return;
    }

    const computeElapsed = () => {
      const originStr = canonicalScan?.started_at || canonicalScan?.created_at;
      if (originStr) {
        return Math.max(0, Math.floor((Date.now() - new Date(originStr).getTime()) / 1000));
      }
      return 0;
    };

    setElapsedSeconds(computeElapsed());
    timerRef.current = setInterval(() => {
      setElapsedSeconds((prev) => {
        const synced = computeElapsed();
        return synced > 0 ? synced : prev + 1;
      });
    }, 1000);

    return () => {
      if (timerRef.current) clearInterval(timerRef.current);
    };
  }, [isLive, canonicalScan?.started_at, canonicalScan?.created_at, canonicalScan?.completed_at]);

  // Finalize terminal transition: fetch verified findings for scanId BEFORE leaving Live View
  const finalizeTerminalScan = async (
    latestScan: Scan,
    isCancelledRef: { current: boolean }
  ) => {
    if (finalizingRef.current || isCancelledRef.current) return;
    finalizingRef.current = true;

    logScanDiagnostic('scan.terminal_detected', {
      scan_id: latestScan.id,
      previous_status: latestScanRef.current?.status,
      incoming_status: latestScan.status,
      previous_stage: latestScanRef.current?.current_stage,
      incoming_stage: latestScan.current_stage,
      polling_action: 'stop',
      navigation_decision:
        latestScan.status === 'COMPLETED' || latestScan.status === 'PARTIAL_SUCCESS'
          ? 'fetch_results_then_open_workspace'
          : 'fetch_results_then_show_terminal_state',
    });

    setBackendProgressPct(100);
    setStage(latestScan.status === 'FAILED' ? 'AI Analysis' : 'Cleaning Up');
    if (latestScan.error_message || latestScan.ai_error) {
      setLocalError(latestScan.error_message || latestScan.ai_error || null);
    }

    try {
      await dispatch(fetchVulnerabilities(latestScan.id)).unwrap();
    } catch {
      // Even if findings fetch fails transiently, update scan status so UI does not stay at 97%
    }

    if (!isCancelledRef.current) {
      dispatch(
        updateActiveScan({
          ...latestScan,
          id: latestScan.id,
          progress_pct: 100,
        })
      );
    }
  };

  // Single authoritative HTTP polling loop + WebSocket listener per scanId
  useEffect(() => {
    if (!scanId || !isLive) return;

    const effectCancelled = { current: false };
    let pollInFlight = false;
    let pollController: AbortController | null = null;
    let ws: WebSocket | null = null;

    logScanDiagnostic('polling.started', {
      scan_id: scanId,
      previous_status: scanStatus,
      api_endpoint: `/api/v1/reviews/scans/${scanId}/`,
      polling_action: 'start',
    });

    const runPoll = async () => {
      if (effectCancelled.current || finalizingRef.current || pollInFlight) return;
      pollInFlight = true;
      const mySeq = ++requestSeqRef.current;
      pollController = new AbortController();

      try {
        const latest = await scanService.getScan(scanId, pollController.signal);
        if (effectCancelled.current || mySeq < requestSeqRef.current) return;
        if (latest.id !== scanId) {
          logScanDiagnostic('polling.ignored_mismatched_scan', {
            scan_id: scanId,
            incoming_status: latest.status,
            detail: `Received unexpected id ${latest.id}`,
          });
          return;
        }

        // Reject stale active/queued API responses if local state is already terminal
        if (
          latestScanRef.current &&
          isTerminalScanStatus(latestScanRef.current.status) &&
          !isTerminalScanStatus(latest.status)
        ) {
          logScanDiagnostic('polling.ignored_stale_non_terminal', {
            scan_id: scanId,
            previous_status: latestScanRef.current.status,
            incoming_status: latest.status,
            polling_action: 'skip_stale',
          });
          return;
        }

        const signature = `${latest.status}|${latest.current_stage}|${latest.progress_pct}|${latest.processed_files}|${latest.total_vulnerabilities}`;
        if (signature !== latestSignatureRef.current) {
          latestSignatureRef.current = signature;
          lastActivityRef.current = Date.now();
          logScanDiagnostic('polling.state_progressed', {
            scan_id: scanId,
            previous_status: latestScanRef.current?.status,
            incoming_status: latest.status,
            previous_stage: latestScanRef.current?.current_stage,
            incoming_stage: latest.current_stage,
            api_endpoint: `/api/v1/reviews/scans/${scanId}/`,
            polling_action: 'tick',
          });

          if (!isTerminalScanStatus(latest.status)) {
            dispatch(updateActiveScan(latest));
            if (latest.total_vulnerabilities > vulnerabilities.length) {
              dispatch(fetchVulnerabilities(scanId));
            }
          }
        }

        if (isTerminalScanStatus(latest.status)) {
          clearInterval(pollTimer);
          ws?.close();
          await finalizeTerminalScan(latest, effectCancelled);
          return;
        }

        const idleSec = (Date.now() - lastActivityRef.current) / 1000;
        if (latest.status === 'QUEUED' && idleSec > 20) {
          setCurrentScanner('Waiting for Celery background worker...');
        }

        if (idleSec > MAX_STALE_POLL_SECONDS) {
          clearInterval(pollTimer);
          setLocalError('Background worker stopped responding. Please retry the scan.');
          dispatch(
            updateActiveScan({
              id: scanId,
              status: latest.total_vulnerabilities > 0 ? 'PARTIAL_SUCCESS' : 'FAILED',
              progress_pct: 100,
              error_message: 'Background worker stopped responding during scan.',
            })
          );
        }
      } catch (err: unknown) {
        const isAbort = (err as { name?: string })?.name === 'CanceledError' || (err as { name?: string })?.name === 'AbortError';
        if (!isAbort && !effectCancelled.current) {
          logScanDiagnostic('polling.network_retry', {
            scan_id: scanId,
            api_endpoint: `/api/v1/reviews/scans/${scanId}/`,
            polling_action: 'retry',
          });
        }
      } finally {
        pollInFlight = false;
      }
    };

    // WebSocket real-time channel (optional accelerator; HTTP polling remains authoritative)
    const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const rawWsHost =
      import.meta.env.VITE_WS_HOST ||
      import.meta.env.VITE_API_BASE_URL ||
      window.location.host ||
      '127.0.0.1:8000';
    const wsHost = rawWsHost.replace(/^https?:\/\//, '').replace(/\/+$/, '');
    ws = new WebSocket(`${wsProtocol}//${wsHost}/ws/scans/${scanId}/`);

    ws.onopen = () => {
      if (effectCancelled.current) return;
      setWsConnected(true);
      lastActivityRef.current = Date.now();
    };

    ws.onerror = () => {
      if (!effectCancelled.current) setWsConnected(false);
    };

    ws.onclose = () => {
      if (!effectCancelled.current) {
        setWsConnected(false);
        // Immediately reconcile via HTTP when WS disconnects so terminal events are never missed
        void runPoll();
      }
    };

    ws.onmessage = async (event) => {
      if (effectCancelled.current || finalizingRef.current) return;
      lastActivityRef.current = Date.now();
      let message: { type?: string; data?: Record<string, unknown> };
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      if (message.type !== 'scan_update' || !message.data) return;
      const payload = message.data as Record<string, any>;

      if (payload.id && payload.id !== scanId) return;

      // Ignore stale WS events once a terminal state exists
      if (
        latestScanRef.current &&
        isTerminalScanStatus(latestScanRef.current.status) &&
        (!payload.status || !isTerminalScanStatus(payload.status))
      ) {
        return;
      }

      if (payload.type === 'stage_update' && payload.stage) {
        setStage(payload.stage);
        setCurrentScanner(
          payload.stage === 'AI Analysis' ? 'Waiting for AI provider response...' : payload.stage
        );
      }

      if (typeof payload.progress_pct === 'number') {
        setBackendProgressPct((prev) => Math.max(prev, payload.progress_pct));
      }

      if (payload.progress) {
        setProgress(payload.progress);
      }

      if (payload.scanner) {
        setCurrentScanner(payload.scanner);
        if (payload.stage) {
          setStage(payload.stage);
        }
      }

      if (payload.file) {
        setCurrentFile(payload.file);
      }

      if (payload.type === 'new_vulnerability' && payload.vulnerability) {
        dispatch(
          appendVulnerabilities({
            scanId,
            items: filterFindingsForScan([payload.vulnerability], scanId),
          })
        );
      }

      if (payload.type === 'batch_vulnerabilities' && payload.vulnerabilities) {
        dispatch(
          appendVulnerabilities({
            scanId,
            items: filterFindingsForScan(payload.vulnerabilities, scanId),
          })
        );
      }

      if (payload.error_message) {
        setLocalError(payload.error_message);
      }

      if (payload.status && isTerminalScanStatus(payload.status)) {
        // Fetch authoritative scan detail from REST API before navigating/transitioning
        clearInterval(pollTimer);
        try {
          const authoritative = await scanService.getScan(scanId);
          await finalizeTerminalScan(authoritative, effectCancelled);
        } catch {
          const fallbackScan: Scan = {
            ...(latestScanRef.current as Scan),
            id: scanId,
            status: payload.status,
            current_stage: payload.current_stage || payload.status,
            progress_pct: 100,
            error_message: payload.error_message || latestScanRef.current?.error_message,
          };
          await finalizeTerminalScan(fallbackScan, effectCancelled);
        }
      }
    };

    const handleVisibilityOrOnline = () => {
      if (document.visibilityState === 'visible') {
        void runPoll();
      }
    };

    document.addEventListener('visibilitychange', handleVisibilityOrOnline);
    window.addEventListener('online', handleVisibilityOrOnline);

    // Run immediately on mount, then every POLL_INTERVAL_MS
    void runPoll();
    const pollTimer = setInterval(() => {
      void runPoll();
    }, POLL_INTERVAL_MS);

    return () => {
      effectCancelled.current = true;
      clearInterval(pollTimer);
      pollController?.abort();
      document.removeEventListener('visibilitychange', handleVisibilityOrOnline);
      window.removeEventListener('online', handleVisibilityOrOnline);
      ws?.close();
      logScanDiagnostic('polling.stopped', {
        scan_id: scanId,
        previous_status: latestScanRef.current?.status,
        polling_action: 'stop',
      });
    };
  }, [scanId, isLive, dispatch]);

  const filesPerSecond =
    elapsedSeconds > 0 && progress.processed_files > 0
      ? progress.processed_files / elapsedSeconds
      : 0;

  const histAvg =
    canonicalScan?.historical_avg_seconds ??
    canonicalScan?.analysis_metadata?.historical_avg_seconds ??
    null;
  let etaSeconds = 0;
  if (isLive) {
    if (histAvg && histAvg > 0) {
      etaSeconds = Math.max(0, Math.round(histAvg - elapsedSeconds));
    } else if (filesPerSecond > 0 && progress.total_files > progress.processed_files) {
      const remaining = progress.total_files - progress.processed_files;
      etaSeconds = Math.max(1, Math.round(remaining / filesPerSecond));
    }
  }

  const currentFolder = currentFile
    ? (currentFile.split('/').slice(0, -1).join('/') || '/') + '/'
    : stage;

  const overallProgressPct = isTerminalScanStatus(scanStatus)
    ? 100
    : Math.max(0, Math.min(99, Math.round(backendProgressPct)));

  const value: LiveScanContextType = {
    scanId,
    isLive,
    status: scanStatus,
    stage,
    progress,
    overallProgressPct,
    elapsedSeconds,
    etaSeconds,
    filesPerSecond,
    currentFile,
    currentFolder,
    currentScanner,
    aiStatus,
    stageTimestamps: canonicalScan?.stage_timestamps,
    errorMessage,
    wsConnected,
    vulnerabilities,
  };

  return <LiveScanContext.Provider value={value}>{children}</LiveScanContext.Provider>;
};
