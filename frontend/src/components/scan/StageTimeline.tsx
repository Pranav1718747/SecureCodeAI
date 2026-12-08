import React from 'react';
import { motion } from 'framer-motion';
import { CheckCircle2, Loader2, Circle, AlertCircle, AlertTriangle, Activity } from 'lucide-react';

const STAGE_ORDER = [
  'Cloning Repository',
  'Analyzing File Tree',
  'Static Security Scanning',
  'Findings Aggregation',
  'Building Workflow Plan',
  'AI Analysis',
  'Cleaning Up',
];

const STAGE_ALIASES: Record<string, string> = {
  'Language Detection': 'Analyzing File Tree',
  'Dependency Analysis': 'Static Security Scanning',
  'AST Parsing': 'Static Security Scanning',
  'Semgrep Scan': 'Static Security Scanning',
  'Bandit Scan': 'Static Security Scanning',
  'Secret Detection': 'Static Security Scanning',
  'Static Analysis': 'Static Security Scanning',
  'Completed': 'Cleaning Up',
  'Completed (Partial AI)': 'Cleaning Up',
  'Failed': 'AI Analysis',
  'Cancelled': 'Cleaning Up',
};

const STAGE_LABEL_TO_KEY: Record<string, string> = {
  'Cloning Repository': 'CLONING',
  'Analyzing File Tree': 'ANALYZING',
  'Static Security Scanning': 'STATIC_SCANNING',
  'Findings Aggregation': 'FINDINGS_AGGREGATION',
  'Building Workflow Plan': 'WORKFLOW_PLANNING',
  'AI Analysis': 'AI_ANALYSIS',
  'Cleaning Up': 'FINALIZING',
};

interface StageTimelineProps {
  currentStage: string;
  status: string;
  aiStatus?: string;
  stageTimestamps?: Record<string, { label?: string; started_at?: string; completed_at?: string; duration_ms?: number; status?: string }>;
  errorMessage?: string | null;
}

export const StageTimeline: React.FC<StageTimelineProps> = ({
  currentStage,
  status,
  aiStatus,
  stageTimestamps,
  errorMessage,
}) => {
  const normalizedStage = STAGE_ALIASES[currentStage] || currentStage;
  const isTerminalSuccess = status === 'COMPLETED' || status === 'PARTIAL_SUCCESS';
  const isTerminalFailure = status === 'FAILED' || status === 'CANCELLED';

  let currentIndex = STAGE_ORDER.indexOf(normalizedStage);
  if (isTerminalSuccess) currentIndex = STAGE_ORDER.length;
  if (currentIndex === -1 && isTerminalFailure) currentIndex = STAGE_ORDER.indexOf('AI Analysis');

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      whileHover={{ y: -3, transition: { duration: 0.25 } }}
      className="bg-[#111827] border border-white/[0.08] hover:border-[#18E6A8]/30 p-6 rounded-2xl shadow-[0_8px_32px_rgba(0,0,0,0.3)] h-full flex flex-col transition-all duration-200"
    >
      <h3 className="text-sm font-mono font-bold text-[#F8FAFC] mb-6 border-b border-white/[0.08] pb-3.5 flex items-center gap-2.5 uppercase tracking-wider">
        <Activity className="h-4 w-4 text-[#18E6A8]" />
        Scan Pipeline
      </h3>

      <div className="flex-1 overflow-y-auto space-y-4 pr-2 custom-scrollbar font-mono text-xs">
        {STAGE_ORDER.map((stage, index) => {
          const tsKey = STAGE_LABEL_TO_KEY[stage];
          const tsEntry = tsKey && stageTimestamps ? stageTimestamps[tsKey] : undefined;
          const isCleanupAfterTerminal = isTerminalFailure && stage === 'Cleaning Up';
          const isDegradedAI =
            stage === 'AI Analysis' &&
            (status === 'PARTIAL_SUCCESS' || aiStatus === 'DEGRADED');
          const isCompleted =
            !isDegradedAI &&
            (Boolean(tsEntry?.completed_at) ||
              tsEntry?.status === 'COMPLETED' ||
              index < currentIndex ||
              isTerminalSuccess ||
              isCleanupAfterTerminal);
          const isCurrent =
            index === currentIndex && !isCompleted && !isTerminalSuccess && !isCleanupAfterTerminal;
          const isPending =
            !isCompleted && !isCurrent && index > currentIndex && !isTerminalSuccess && !isCleanupAfterTerminal;
          const isFailed =
            tsEntry?.status === 'FAILED' ||
            (isTerminalFailure && index === currentIndex && !isCleanupAfterTerminal);

          return (
            <motion.div
              key={stage}
              initial={{ opacity: 0, x: -10 }}
              animate={{ opacity: 1, x: 0 }}
              transition={{ delay: index * 0.04 }}
              className="flex items-start gap-3 group"
            >
              <div className="flex flex-col items-center mt-0.5">
                {isDegradedAI && <AlertTriangle className="h-4 w-4 text-[#FBBF24]" />}
                {isCompleted && <CheckCircle2 className="h-4 w-4 text-[#18E6A8]" />}
                {isCurrent && !isFailed && <Loader2 className="h-4 w-4 text-blue-400 animate-spin" />}
                {isFailed && <AlertCircle className="h-4 w-4 text-[#F05B68]" />}
                {isPending && <Circle className="h-4 w-4 text-[#64748B]" />}
                {index < STAGE_ORDER.length - 1 && (
                  <div
                    className={`w-0.5 h-6 my-1 rounded-full ${
                      isCompleted ? 'bg-[#18E6A8]/40' : 'bg-white/[0.06]'
                    }`}
                  />
                )}
              </div>

              <div className="flex-1 min-w-0">
                <div className="flex items-center justify-between gap-2">
                  <div
                    className={`text-xs font-semibold transition-colors ${
                      isDegradedAI
                        ? 'text-[#FBBF24]'
                        : isCurrent
                        ? 'text-[#18E6A8]'
                        : isCompleted
                        ? 'text-[#F8FAFC]'
                        : 'text-[#64748B]'
                    }`}
                  >
                    {stage}
                  </div>
                  {typeof tsEntry?.duration_ms === 'number' && (
                    <span className="text-[10px] text-[#64748B] font-mono">
                      {tsEntry.duration_ms >= 1000
                        ? `${(tsEntry.duration_ms / 1000).toFixed(1)}s`
                        : `${tsEntry.duration_ms}ms`}
                    </span>
                  )}
                </div>

                {isCurrent && !isFailed && (
                  <motion.div
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    className="text-[10px] text-blue-400 mt-0.5 font-bold animate-pulse"
                  >
                    {stage === 'AI Analysis'
                      ? 'Waiting for AI provider response...'
                      : 'Executing stage...'}
                  </motion.div>
                )}

                {isDegradedAI && (
                  <div className="text-[10px] text-[#FBBF24] mt-0.5 font-bold">
                    {errorMessage || 'AI analysis degraded; deterministic findings preserved.'}
                  </div>
                )}

                {isFailed && (
                  <div className="text-[10px] text-[#F05B68] mt-0.5 font-bold">
                    {errorMessage || 'Stage execution failed'}
                  </div>
                )}
              </div>
            </motion.div>
          );
        })}
      </div>
    </motion.div>
  );
};
