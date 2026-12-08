/**
 * Development-only diagnostic logger for tracing frontend scan lifecycle transitions.
 * Emits structured logs in DEV builds only and never logs credentials, tokens, or source code.
 */

export interface ScanDiagnosticPayload {
  scan_id: string;
  previous_status?: string;
  incoming_status?: string;
  previous_stage?: string;
  incoming_stage?: string;
  api_endpoint?: string;
  navigation_decision?: string;
  polling_action?: 'start' | 'stop' | 'tick' | 'retry' | 'skip_stale';
  detail?: string;
}

const isDevMode = (): boolean => {
  try {
    return Boolean((import.meta as unknown as { env?: { DEV?: boolean } }).env?.DEV);
  } catch {
    return false;
  }
};

export const logScanDiagnostic = (event: string, payload: ScanDiagnosticPayload): void => {
  if (!isDevMode()) {
    return;
  }

  console.debug('[SecureCodeAI:ScanLifecycle]', {
    event,
    timestamp: new Date().toISOString(),
    ...payload,
  });
};
