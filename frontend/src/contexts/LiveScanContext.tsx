import { createContext, useContext, useState, useEffect, ReactNode, useRef } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { AppDispatch, RootState } from '../store';
import { updateActiveScan, appendVulnerabilities, fetchScanDetail, fetchVulnerabilities } from '../store/scanSlice';
import { scanService } from '../services/scanService';
import { Vulnerability } from '../types/scan';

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
  errorMessage: string | null;
  wsConnected: boolean;
  vulnerabilities: Vulnerability[];
}

const STAGE_WEIGHTS: Record<string, number> = {
  "Cloning Repository": 5,
  "Analyzing File Tree": 10,
  "Language Detection": 10,
  "Dependency Analysis": 10,
  "AST Parsing": 15,
  "Semgrep Scan": 20,
  "Bandit Scan": 10,
  "Secret Detection": 5,
  "Building Workflow Plan": 5,
  "AI Analysis": 9,
  "Cleaning Up": 1
};

const STAGE_ORDER = Object.keys(STAGE_WEIGHTS);
const MAX_POLL_DURATION_SECONDS = 360; // Bounded safety ceiling matching Celery 300s hard limit

const LiveScanContext = createContext<LiveScanContextType | null>(null);

export const useLiveScan = () => {
  const context = useContext(LiveScanContext);
  if (!context) throw new Error("useLiveScan must be used within LiveScanProvider");
  return context;
};

export const LiveScanProvider = ({ scanId, children }: { scanId: string, children: ReactNode }) => {
  const dispatch = useDispatch<AppDispatch>();
  const scan = useSelector((state: RootState) => state.scans.activeScan);
  const vulnerabilities = useSelector((state: RootState) => state.scans.vulnerabilities);
  
  const [stage, setStage] = useState<string>("Queued");
  const [progress, setProgress] = useState<ProgressState>({ processed_files: 0, total_files: 0 });
  const [currentFile, setCurrentFile] = useState<string | null>(null);
  const [currentScanner, setCurrentScanner] = useState<string>("Initializing...");
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [wsConnected, setWsConnected] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const lastActivityRef = useRef<number>(Date.now());
  
  const isLive = scan?.status === 'IN_PROGRESS' || scan?.status === 'QUEUED';
  const errorMessage = localError || scan?.error_message || null;
  
  // Timer for elapsed seconds
  useEffect(() => {
    if (isLive) {
      timerRef.current = setInterval(() => setElapsedSeconds(prev => prev + 1), 1000);
    } else if (timerRef.current) {
      clearInterval(timerRef.current);
    }
    return () => { if (timerRef.current) clearInterval(timerRef.current); };
  }, [isLive]);
  
  // WebSocket Connection
  useEffect(() => {
    if (!scanId || !isLive) return;
    
    const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const rawWsHost = import.meta.env.VITE_WS_HOST || '127.0.0.1:8000';
    const wsHost = rawWsHost.replace(/^https?:\/\//, '').replace(/\/+$/, '');
    const ws = new WebSocket(`${wsProtocol}//${wsHost}/ws/scans/${scanId}/`);

    ws.onopen = () => {
      setWsConnected(true);
      lastActivityRef.current = Date.now();
    };

    ws.onerror = () => {
      setWsConnected(false);
    };

    ws.onclose = () => {
      setWsConnected(false);
    };

    ws.onmessage = (event) => {
      lastActivityRef.current = Date.now();
      const message = JSON.parse(event.data);
      if (message.type !== 'scan_update') return;
      const payload = message.data;
      
      if (payload.type === 'stage_update') {
        setStage(payload.stage);
        if (payload.stage === 'Building Workflow Plan' || payload.stage === 'AI Analysis' || payload.stage === 'Cleaning Up') {
          setCurrentScanner(payload.stage);
        }
      }
      
      if (payload.progress) {
        setProgress(payload.progress);
      }
      
      if (payload.scanner) {
        setCurrentScanner(payload.scanner);
        setStage(payload.scanner);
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
      
      if (payload.status === 'COMPLETED' || payload.status === 'FAILED') {
        if (payload.status === 'COMPLETED') {
          setStage('Cleaning Up');
        }
        dispatch(updateActiveScan({
          status: payload.status,
          ...(payload.error_message ? { error_message: payload.error_message } : {}),
        }));
        dispatch(fetchScanDetail(scanId));
        dispatch(fetchVulnerabilities(scanId));
      }
    };
    
    return () => ws.close();
  }, [scanId, isLive, dispatch]);

  // Bounded HTTP Polling Fallback: guarantees UI transitions on WS drops or worker crashes
  useEffect(() => {
    if (!scanId || !isLive) return;

    const pollInterval = setInterval(async () => {
      try {
        const latest = await scanService.getScan(scanId);
        if (latest.status === 'COMPLETED' || latest.status === 'FAILED') {
          if (latest.status === 'COMPLETED') {
            setStage('Cleaning Up');
          }
          if (latest.error_message) {
            setLocalError(latest.error_message);
          }
          dispatch(updateActiveScan(latest));
          dispatch(fetchVulnerabilities(scanId));
          clearInterval(pollInterval);
          return;
        }

        if (latest.status !== scan?.status || latest.total_vulnerabilities !== scan?.total_vulnerabilities) {
          dispatch(updateActiveScan(latest));
          if (latest.status === 'IN_PROGRESS' && stage === 'Queued') {
            setStage('AI Analysis');
            setCurrentScanner('AI Analysis');
          }
          if (latest.total_vulnerabilities > vulnerabilities.length) {
            dispatch(fetchVulnerabilities(scanId));
          }
        }

        // If Celery worker hasn't picked up a QUEUED scan after 20s, surface notice without freezing
        const idleSec = (Date.now() - lastActivityRef.current) / 1000;
        if (latest.status === 'QUEUED' && idleSec > 20) {
          setCurrentScanner('Waiting for Celery background worker...');
        }

        // Bounded safety stop if backend died silently beyond worker hard limit
        if (idleSec > MAX_POLL_DURATION_SECONDS) {
          setLocalError('Scan timed out waiting for background worker response. Please retry the scan.');
          dispatch(updateActiveScan({ status: 'FAILED', error_message: 'Scan timed out waiting for background worker response.' }));
          clearInterval(pollInterval);
        }
      } catch {
        // Ignore transient network poll errors; next tick retries until bounded limit
      }
    }, 4000);

    return () => clearInterval(pollInterval);
  }, [scanId, isLive, dispatch]);

  // Calculations
  const filesPerSecond = elapsedSeconds > 0 && progress.processed_files > 0 
    ? progress.processed_files / elapsedSeconds 
    : 0;
    
  const remainingFiles = progress.total_files > 0 
    ? progress.total_files - progress.processed_files 
    : 0;
    
  const etaSeconds = filesPerSecond > 0 ? Math.round(remainingFiles / filesPerSecond) : 0;
  
  const currentFolder = currentFile 
    ? (currentFile.split('/').slice(0, -1).join('/') || '/') + '/' 
    : 'Preparing...';

  // Weighted Progress Calculation
  let overallProgressPct = 0;
  const currentStageIndex = STAGE_ORDER.indexOf(stage);
  
  if (currentStageIndex === -1 && scan?.status === 'COMPLETED') {
      overallProgressPct = 100;
  } else if (currentStageIndex !== -1) {
    for (let i = 0; i < currentStageIndex; i++) {
        overallProgressPct += STAGE_WEIGHTS[STAGE_ORDER[i]];
    }
    
    const currentWeight = STAGE_WEIGHTS[stage] || 0;
    if (progress.total_files > 0) {
        const stageProgress = (progress.processed_files / progress.total_files) * currentWeight;
        overallProgressPct += stageProgress;
    }
  }

  const value = {
    scanId,
    isLive: isLive || false,
    status: scan?.status || 'UNKNOWN',
    stage,
    progress,
    overallProgressPct: Math.min(100, overallProgressPct),
    elapsedSeconds,
    etaSeconds,
    filesPerSecond,
    currentFile,
    currentFolder,
    currentScanner,
    errorMessage,
    wsConnected,
    vulnerabilities
  };

  return <LiveScanContext.Provider value={value}>{children}</LiveScanContext.Provider>;
};
