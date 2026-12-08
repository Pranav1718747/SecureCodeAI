import { createContext, useContext, useState, useEffect, ReactNode, useRef } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { AppDispatch, RootState } from '../store';
import {
  updateActiveScan,
  appendVulnerabilities,
  fetchScanDetail,
  fetchVulnerabilities,
} from '../store/scanSlice';
import { scanService } from '../services/scanService';
import { Scan, Vulnerability } from '../types/scan';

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
  errorMessage: string | null;
  wsConnected: boolean;
  vulnerabilities: Vulnerability[];
}

const TERMINAL_SCAN_STATUSES = new Set(['COMPLETED', 'PARTIAL_SUCCESS', 'FAILED', 'CANCELLED']);
const MAX_STALE_POLL_SECONDS = 180;

const STAGE_LABEL_FALLBACKS: Record<string, string> = {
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

const resolveStageLabel = (scan?: Partial<Scan> | null): string => {
  if (!scan) return 'Queued';
  if (scan.stage_label) return scan.stage_label;
  if (scan.current_stage && STAGE_LABEL_FALLBACKS[scan.current_stage]) {
    return STAGE_LABEL_FALLBACKS[scan.current_stage];
  }
  if (scan.status && STAGE_LABEL_FALLBACKS[scan.status]) {
    return STAGE_LABEL_FALLBACKS[scan.status];
  }
  return 'Queued';
};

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

  const [stage, setStage] = useState<string>(() => resolveStageLabel(scan));
  const [progress, setProgress] = useState<ProgressState>({
    processed_files: scan?.processed_files || 0,
    total_files: scan?.total_files || 0,
  });
  const [backendProgressPct, setBackendProgressPct] = useState<number>(scan?.progress_pct || 0);
  const [currentFile, setCurrentFile] = useState<string | null>(null);
  const [currentScanner, setCurrentScanner] = useState<string>(() => resolveStageLabel(scan));
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [wsConnected, setWsConnected] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const lastActivityRef = useRef<number>(Date.now());
  const latestSignatureRef = useRef<string>('');
  const mountedRef = useRef<boolean>(true);

  const scanStatus = scan?.status || 'UNKNOWN';
  const isLive = scanStatus === 'IN_PROGRESS' || scanStatus === 'QUEUED';
  const aiStatus = scan?.ai_status || 'PENDING';
  const errorMessage = localError || scan?.error_message || scan?.ai_error || null;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Sync local context state whenever backend scan record updates
  useEffect(() => {
    if (!scan || scan.id !== scanId) return;

    const label = resolveStageLabel(scan);
    if (TERMINAL_SCAN_STATUSES.has(scan.status)) {
      setBackendProgressPct(100);
      setStage(scan.status === 'FAILED' && scan.current_stage === 'AI_ANALYSIS' ? 'AI Analysis' : 'Cleaning Up');
    } else {
      if (typeof scan.progress_pct === 'number' && scan.progress_pct > 0) {
        setBackendProgressPct((prev) => Math.max(prev, scan.progress_pct || 0));
      }
      setStage(label);
    }

    if (typeof scan.total_files === 'number' && scan.total_files > 0) {
      setProgress({
        processed_files: scan.processed_files || 0,
        total_files: scan.total_files,
      });
    }

    if (scan.current_stage === 'AI_ANALYSIS' && scan.ai_status === 'RUNNING') {
      setCurrentScanner('Waiting for AI provider response...');
    } else if (label && scan.status === 'IN_PROGRESS') {
      setCurrentScanner(label);
    }
  }, [scan, scanId]);

  // Compute elapsed seconds cleanly from backend started_at/created_at when available
  useEffect(() => {
    if (!isLive) {
      if (timerRef.current) clearInterval(timerRef.current);
      if (scan?.started_at && scan?.completed_at) {
        const diff = Math.max(
          0,
          Math.floor((new Date(scan.completed_at).getTime() - new Date(scan.started_at).getTime()) / 1000)
        );
        setElapsedSeconds(diff);
      }
      return;
    }

    const computeElapsed = () => {
      const originStr = scan?.started_at || scan?.created_at;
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
  }, [isLive, scan?.started_at, scan?.created_at, scan?.completed_at]);

  // WebSocket Connection (real-time enhancement; HTTP polling remains authoritative fallback)
  useEffect(() => {
    if (!scanId || !isLive) return;

    const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const rawWsHost = import.meta.env.VITE_WS_HOST || '127.0.0.1:8000';
    const wsHost = rawWsHost.replace(/^https?:\/\//, '').replace(/\/+$/, '');
    const ws = new WebSocket(`${wsProtocol}//${wsHost}/ws/scans/${scanId}/`);

    ws.onopen = () => {
      if (!mountedRef.current) return;
      setWsConnected(true);
      lastActivityRef.current = Date.now();
    };

    ws.onerror = () => {
      if (mountedRef.current) setWsConnected(false);
    };

    ws.onclose = () => {
      if (mountedRef.current) setWsConnected(false);
    };

    ws.onmessage = (event) => {
      if (!mountedRef.current) return;
      lastActivityRef.current = Date.now();
      let message: any;
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      if (message.type !== 'scan_update' || !message.data) return;
      const payload = message.data;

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
        dispatch(appendVulnerabilities([payload.vulnerability]));
      }

      if (payload.type === 'batch_vulnerabilities' && payload.vulnerabilities) {
        dispatch(appendVulnerabilities(payload.vulnerabilities));
      }

      if (payload.error_message) {
        setLocalError(payload.error_message);
      }

      if (payload.status && TERMINAL_SCAN_STATUSES.has(payload.status)) {
        setBackendProgressPct(100);
        setStage(payload.status === 'FAILED' ? 'AI Analysis' : 'Cleaning Up');
        dispatch(
          updateActiveScan({
            id: scanId,
            status: payload.status,
            progress_pct: 100,
            ...(payload.current_stage ? { current_stage: payload.current_stage } : {}),
            ...(payload.ai_status ? { ai_status: payload.ai_status } : {}),
            ...(payload.error_message ? { error_message: payload.error_message } : {}),
          })
        );
        dispatch(fetchScanDetail(scanId));
        dispatch(fetchVulnerabilities(scanId));
      }
    };

    return () => ws.close();
  }, [scanId, isLive, dispatch]);

  // Authoritative HTTP Polling Fallback (fixes stale closures & handles Render worker crashes/WS drops)
  useEffect(() => {
    if (!scanId || !isLive) return;

    const pollTick = async () => {
      try {
        const latest = await scanService.getScan(scanId);
        if (!mountedRef.current) return;

        const signature = `${latest.status}|${latest.current_stage}|${latest.progress_pct}|${latest.processed_files}|${latest.total_vulnerabilities}`;
        if (signature !== latestSignatureRef.current) {
          latestSignatureRef.current = signature;
          lastActivityRef.current = Date.now();
          dispatch(updateActiveScan(latest));
          dispatch(fetchVulnerabilities(scanId));
        }

        if (TERMINAL_SCAN_STATUSES.has(latest.status)) {
          setBackendProgressPct(100);
          setStage(latest.status === 'FAILED' ? 'AI Analysis' : 'Cleaning Up');
          if (latest.error_message || latest.ai_error) {
            setLocalError(latest.error_message || latest.ai_error || null);
          }
          dispatch(updateActiveScan(latest));
          dispatch(fetchVulnerabilities(scanId));
          return;
        }

        const idleSec = (Date.now() - lastActivityRef.current) / 1000;
        if (latest.status === 'QUEUED' && idleSec > 20) {
          setCurrentScanner('Waiting for Celery background worker...');
        }

        if (idleSec > MAX_STALE_POLL_SECONDS) {
          // Force one fresh backend re-fetch (which triggers server recover_stale_scans)
          const recovered = await scanService.getScan(scanId);
          dispatch(updateActiveScan(recovered));
          dispatch(fetchVulnerabilities(scanId));
          if (!TERMINAL_SCAN_STATUSES.has(recovered.status)) {
            setLocalError('Background worker stopped responding. Please retry the scan.');
            dispatch(
              updateActiveScan({
                id: scanId,
                status: recovered.total_vulnerabilities > 0 ? 'PARTIAL_SUCCESS' : 'FAILED',
                progress_pct: 100,
                error_message: 'Background worker stopped responding during scan.',
              })
            );
          }
        }
      } catch {
        // Ignore transient network poll error; next tick retries.
      }
    };

    const pollInterval = setInterval(pollTick, 3000);
    return () => clearInterval(pollInterval);
  }, [scanId, isLive, dispatch]);

  const filesPerSecond =
    elapsedSeconds > 0 && progress.processed_files > 0
      ? progress.processed_files / elapsedSeconds
      : 0;

  // Honest ETA: only use persisted historical average or actual measured throughput; never fabricate
  const histAvg = scan?.historical_avg_seconds ?? scan?.analysis_metadata?.historical_avg_seconds ?? null;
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

  const overallProgressPct = TERMINAL_SCAN_STATUSES.has(scanStatus)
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
    errorMessage,
    wsConnected,
    vulnerabilities,
  };

  return <LiveScanContext.Provider value={value}>{children}</LiveScanContext.Provider>;
};
