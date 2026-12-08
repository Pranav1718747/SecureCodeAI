export type ScanStatus =
  | 'QUEUED'
  | 'IN_PROGRESS'
  | 'COMPLETED'
  | 'PARTIAL_SUCCESS'
  | 'FAILED'
  | 'CANCELLED'
  | 'ARCHIVED';

export interface ScanAnalysisMetadata {
  historical_avg_seconds?: number | null;
  total_repo_files?: number;
  current_file?: string | null;
  static_scanned_files?: number;
  static_findings_saved?: number;
  static_duplicates_removed?: number;
  static_scanners?: Array<Record<string, any>>;
  ai_batches_completed?: number;
  ai_batches_failed?: number;
  ai_tokens_used?: number;
  ai_retry_count?: number;
  ai_budget_exhausted?: boolean;
  truncated_files?: string[];
  skipped_low_priority_files?: string[];
  cleanup_completed?: boolean;
  total_duration_ms?: number;
}

export interface ScanStageTimestamp {
  label?: string;
  started_at?: string;
  completed_at?: string;
  duration_ms?: number;
  status?: string;
}

export interface Scan {
  id: string;
  repository: string; // ID
  branch_name: string;
  commit_hash: string | null;
  status: ScanStatus;
  current_stage?: string;
  stage_label?: string;
  progress_pct?: number;
  processed_files?: number;
  total_files?: number;
  ai_status?: 'PENDING' | 'RUNNING' | 'COMPLETED' | 'DEGRADED' | 'FAILED' | 'SKIPPED';
  ai_provider?: string | null;
  ai_model?: string | null;
  ai_error?: string | null;
  historical_avg_seconds?: number | null;
  analysis_metadata?: ScanAnalysisMetadata;
  stage_timestamps?: Record<string, ScanStageTimestamp>;
  total_vulnerabilities: number;
  trigger_source: string;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  error_message?: string;
  custom_name?: string;
  is_pinned?: boolean;
  is_archived?: boolean;
}

export interface Vulnerability {
  id: string;
  scan: string; // ID
  cwe_id: string;
  owasp_category: string;
  title: string;
  description: string;
  severity: 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW';
  confidence_score: number;
  file_path: string;
  line_start: number;
  line_end: number;
  snippet: string;
  code_context?: string;
  language?: string;
  context_line_start?: number;
  is_false_positive: boolean;
  created_at: string;
}

export interface ValidationCheckResult {
  name: string;
  command: string;
  status: 'PASSED' | 'FAILED' | 'NOT_RUN';
  passed: boolean | null;
  exit_code: number | null;
  duration_ms?: number;
  output?: string;
}

export interface PatchValidation {
  patch_apply_passed?: boolean | null;
  semgrep_passed: boolean | null;
  bandit_passed: boolean | null;
  syntax_passed: boolean | null;
  compilation_passed: boolean | null;
  tests_passed?: boolean | null;
  status?: 'VERIFIED' | 'FAILED' | 'NOT_RUN' | 'RUNNING' | 'UNKNOWN';
  total_duration_ms?: number;
  checks?: ValidationCheckResult[];
}

export interface FallbackFix {
  reason: string;
  limitations: string;
  confidence: string;
  before: string;
  after: string;
}

export interface AIPatchResponse {
  summary: string;
  reasoning: string;
  patch: string;
  diff: string;
  confidence: number;
  breaking_change: boolean;
  files_modified: string[];
  validation: PatchValidation;
  commit_message: string;
  pr_title: string;
  pr_description: string;
  fallback_fix?: FallbackFix;
  metadata?: {
    status?: string;
    source?: string;
    provider?: string;
    model_id?: string;
    retry_count?: number;
  };
}

export interface Patch {
  id: string;
  vulnerability: string; // ID
  suggested_by_agent?: string;
  diff_content: string;
  explanation: string;
  status: 'GENERATED' | 'VERIFYING' | 'VERIFIED' | 'PR_PREVIEW' | 'PR_OPENED' | 'ACCEPTED' | 'REJECTED';
  ai_response_json?: AIPatchResponse;
  pr_preview_data?: any;
  branch_name?: string;
  commit_sha?: string;
  pr_number?: number;
  pr_url?: string;
  created_at: string;
}

export interface AnalysisReport {
  business_impact: string;
  compliance_impact: string;
  remediation: string;
  secure_example: string;
  attack_scenario: string;
  fallback_fix: FallbackFix;
}

export interface GitCommandError {
  success: boolean;
  stage: string;
  command: string;
  stdout: string;
  stderr: string;
  exit_code: number;
  duration_ms: number;
  category: string;
  reason: string;
  human_message: string;
  possible_fixes: string[];
  error?: string; // Fallback for unknown errors
}
