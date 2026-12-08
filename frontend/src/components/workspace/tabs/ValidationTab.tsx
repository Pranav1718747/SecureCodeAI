import { Vulnerability, Patch } from '../../../types/scan';
import { ShieldCheck, ServerCrash, Cpu, Activity, CheckCircle2, ChevronRight, XCircle, HelpCircle, Loader2, Play } from 'lucide-react';
import { motion } from 'framer-motion';

interface ValidationTabProps {
  vuln: Vulnerability;
  patch: Patch;
  isVerifying?: boolean;
  onVerify?: () => void;
}

type CheckState = 'passed' | 'failed' | 'not_run';

const getCheckState = (val: boolean | null | undefined): CheckState => {
  if (val === true) return 'passed';
  if (val === false) return 'failed';
  return 'not_run';
};

export const ValidationTab = ({ vuln: _vuln, patch, isVerifying = false, onVerify }: ValidationTabProps) => {
  const v = patch.ai_response_json?.validation;
  const hasRealDiff = Boolean((patch.diff_content || '').trim().length > 0 && (patch.diff_content || '').includes('@@'));
  const patchApplyState = getCheckState(v?.patch_apply_passed);
  const syntaxState = getCheckState(v?.syntax_passed);
  const semgrepState = getCheckState(v?.semgrep_passed);
  const banditState = getCheckState(v?.bandit_passed);
  const compilationState = getCheckState(v?.compilation_passed);
  const testsState = getCheckState(v?.tests_passed);

  const states = [patchApplyState, syntaxState, semgrepState, banditState, compilationState, testsState];
  const isRunning = isVerifying || v?.status === 'RUNNING' || patch.status === 'VERIFYING';
  const anyFailed = !isRunning && (!hasRealDiff || patch.status === 'REJECTED' || v?.status === 'FAILED' || states.includes('failed'));
  const anyPassed = states.includes('passed');
  const isVerified = !isRunning && !anyFailed && hasRealDiff && anyPassed && v?.status === 'VERIFIED';
  const isNotRun = !isRunning && !anyFailed && !isVerified;

  const confidence = patch.ai_response_json?.confidence ?? 0;
  const isRejected = anyFailed;
  const checks = Array.isArray(v?.checks) ? v.checks : [];

  const renderCheckBadge = (state: CheckState) => {
    if (state === 'passed') {
      return (
        <span className="flex items-center gap-1 font-bold text-[#18E6A8]">
          <CheckCircle2 className="h-4 w-4" />
          Passed
        </span>
      );
    }
    if (state === 'failed') {
      return (
        <span className="flex items-center gap-1 font-bold text-[#F05B68]">
          <XCircle className="h-4 w-4" />
          Failed
        </span>
      );
    }
    return (
      <span className="flex items-center gap-1 font-bold text-[#FBBF24]">
        <HelpCircle className="h-4 w-4" />
        Not Run
      </span>
    );
  };

  return (
    <div className="p-6 md:p-8 space-y-8 max-w-4xl mx-auto custom-scrollbar pb-24 font-sans text-[#F8FAFC]">

      {/* Verification Status Banner */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        whileHover={{ y: -3, transition: { duration: 0.25 } }}
        className={
          isRejected
            ? 'bg-[#F05B68]/10 border border-[#F05B68]/30 rounded-2xl p-6 flex flex-col md:flex-row items-center gap-6 shadow-[0_8px_32px_rgba(0,0,0,0.36)] transition-all'
            : isNotRun
            ? 'bg-[#FBBF24]/10 border border-[#FBBF24]/30 rounded-2xl p-6 flex flex-col md:flex-row items-center gap-6 shadow-[0_8px_32px_rgba(0,0,0,0.36)] transition-all'
            : 'bg-[#18E6A8]/10 border border-[#18E6A8]/30 rounded-2xl p-6 flex flex-col md:flex-row items-center gap-6 shadow-[0_8px_32px_rgba(0,0,0,0.36)] transition-all'
        }
      >
        <div
          className={
            isRejected
              ? 'p-4 bg-[#F05B68]/20 rounded-2xl flex-shrink-0 border border-[#F05B68]/30'
              : isNotRun
              ? 'p-4 bg-[#FBBF24]/20 rounded-2xl flex-shrink-0 border border-[#FBBF24]/30'
              : 'p-4 bg-[#18E6A8]/20 rounded-2xl flex-shrink-0 border border-[#18E6A8]/30'
          }
        >
          {isRunning ? (
            <Loader2 className="h-10 w-10 text-[#18E6A8] animate-spin" />
          ) : isRejected ? (
            <XCircle className="h-10 w-10 text-[#F05B68]" />
          ) : isNotRun ? (
            <HelpCircle className="h-10 w-10 text-[#FBBF24]" />
          ) : (
            <ShieldCheck className="h-10 w-10 text-[#18E6A8]" />
          )}
        </div>
        <div className="flex-1 text-center md:text-left">
          <h2
            className={
              isRunning
                ? 'text-xl font-bold text-[#18E6A8] mb-1'
                : isRejected
                ? 'text-xl font-bold text-[#F05B68] mb-1'
                : isNotRun
                ? 'text-xl font-bold text-[#FBBF24] mb-1'
                : 'text-xl font-bold text-[#18E6A8] mb-1'
            }
          >
            {isRunning
              ? 'Running Isolated Patch Validation...'
              : isRejected
              ? 'Patch Verification Failed'
              : isNotRun
              ? 'Validation Not Run'
              : 'Patch Verified Safe'}
          </h2>
          <p className="text-xs text-[#94A3B8] leading-relaxed">
            {isRunning
              ? 'Applying diff in isolated temporary worktree and executing syntax, security, and test checks.'
              : isRejected
              ? 'This AI-generated patch failed automated applicability, security, or syntax checks and cannot be merged.'
              : isNotRun
              ? 'No verification checks have executed with positive evidence for this patch yet. Click Run Validation to execute worktree checks.'
              : 'This AI-generated patch applied cleanly and passed all executed security and syntax verification checks.'}
          </p>
          {onVerify && (
            <div className="mt-3">
              <button
                onClick={onVerify}
                disabled={isRunning || !hasRealDiff}
                className="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-xl bg-[#151E2D] hover:bg-[#1E293B] border border-white/[0.12] text-xs font-mono font-bold text-[#F8FAFC] disabled:opacity-50"
              >
                {isRunning ? <Loader2 className="h-3.5 w-3.5 animate-spin text-[#18E6A8]" /> : <Play className="h-3.5 w-3.5 text-[#18E6A8]" />}
                {isRunning ? 'Validating...' : isNotRun ? 'Run Validation' : 'Re-run Validation'}
              </button>
            </div>
          )}
        </div>
        <div className="flex flex-col gap-2 shrink-0 w-full md:w-auto mt-4 md:mt-0 font-mono text-xs">
          <div className="flex items-center justify-between gap-4">
            <span className="text-[#94A3B8]">Patch Apply</span>
            {renderCheckBadge(patchApplyState)}
          </div>
          <div className="flex items-center justify-between gap-4">
            <span className="text-[#94A3B8]">Syntax Check</span>
            {renderCheckBadge(syntaxState)}
          </div>
          <div className="flex items-center justify-between gap-4">
            <span className="text-[#94A3B8]">Semgrep Check</span>
            {renderCheckBadge(semgrepState)}
          </div>
          <div className="flex items-center justify-between gap-4">
            <span className="text-[#94A3B8]">Bandit Check</span>
            {renderCheckBadge(banditState)}
          </div>
          <div className="flex items-center justify-between gap-4">
            <span className="text-[#94A3B8]">Targeted Tests</span>
            {renderCheckBadge(testsState)}
          </div>
        </div>
      </motion.div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {/* Risk Reduction Card */}
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.1 }}
          whileHover={{ y: -3, transition: { duration: 0.25 } }}
          className="bg-[#111827] border border-white/[0.08] hover:border-[#18E6A8]/30 rounded-2xl p-6 shadow-[0_8px_32px_rgba(0,0,0,0.3)] transition-all duration-200"
        >
          <h3 className="text-xs font-mono font-bold text-[#94A3B8] uppercase tracking-wider mb-6 flex items-center gap-2">
            <Activity className="h-4 w-4 text-[#18E6A8]" />
            Risk Reduction
          </h3>
          <div className="flex items-center justify-between font-mono">
            <div className="flex flex-col items-center">
              <span
                className={`text-3xl font-bold mb-1 ${
                  _vuln.severity === 'CRITICAL'
                    ? 'text-[#F05B68]'
                    : _vuln.severity === 'HIGH'
                    ? 'text-[#FBBF24]'
                    : 'text-blue-400'
                }`}
              >
                {_vuln.severity === 'CRITICAL'
                  ? '98'
                  : _vuln.severity === 'HIGH'
                  ? '75'
                  : _vuln.severity === 'MEDIUM'
                  ? '50'
                  : '25'}
              </span>
              <span className="text-[10px] text-[#94A3B8] uppercase tracking-wider font-bold">
                Original Risk
              </span>
            </div>

            <div className="flex-1 flex items-center px-4 relative">
              <div className="h-0.5 w-full bg-[#151E2D] absolute top-1/2 left-0 -translate-y-1/2" />
              <motion.div
                className={`absolute top-1/2 left-0 h-0.5 -translate-y-1/2 ${
                  isRejected
                    ? 'bg-[#64748B]'
                    : 'bg-[#18E6A8] shadow-[0_0_10px_rgba(24,230,168,0.5)]'
                }`}
                initial={{ width: 0 }}
                animate={{ width: isRejected ? '10%' : '100%' }}
                transition={{ duration: 1.5, delay: 0.5, ease: 'easeOut' }}
              />
              <ChevronRight
                className={`h-6 w-6 absolute right-1 top-1/2 -translate-y-1/2 bg-[#111827] z-10 ${
                  isRejected ? 'text-[#64748B]' : 'text-[#18E6A8]'
                }`}
              />
            </div>

            <div className="flex flex-col items-center">
              <span
                className={`text-3xl font-bold mb-1 ${
                  isRejected ? 'text-[#64748B]' : isNotRun ? 'text-[#FBBF24]' : 'text-[#18E6A8]'
                }`}
              >
                {isRejected
                  ? _vuln.severity === 'CRITICAL'
                    ? '98'
                    : '75'
                  : isNotRun
                  ? '--'
                  : '5'}
              </span>
              <span className="text-[10px] text-[#94A3B8] uppercase tracking-wider font-bold">
                New Risk
              </span>
            </div>
          </div>
        </motion.div>

        {/* AI Confidence Card */}
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.2 }}
          whileHover={{ y: -3, transition: { duration: 0.25 } }}
          className="bg-[#111827] border border-white/[0.08] hover:border-[#18E6A8]/30 rounded-2xl p-6 shadow-[0_8px_32px_rgba(0,0,0,0.3)] transition-all duration-200"
        >
          <h3 className="text-xs font-mono font-bold text-[#94A3B8] uppercase tracking-wider mb-6 flex items-center gap-2">
            <Cpu className="h-4 w-4 text-[#18E6A8]" />
            AI Confidence
          </h3>
          <div className="flex items-end gap-3 mb-2 font-mono">
            <span className="text-3xl font-bold text-[#18E6A8]">{confidence}%</span>
            <span className="text-xs text-[#94A3B8] mb-1 font-semibold">
              {confidence > 90
                ? 'Very High Confidence'
                : confidence > 70
                ? 'High Confidence'
                : 'Medium Confidence'}
            </span>
          </div>
          <div className="w-full bg-[#151E2D] border border-white/[0.06] rounded-full h-2 mb-4 overflow-hidden">
            <div
              className="bg-[#18E6A8] h-2 rounded-full transition-all duration-1000 shadow-[0_0_10px_rgba(24,230,168,0.5)]"
              style={{ width: `${confidence}%` }}
            />
          </div>
          <p className="text-xs text-[#94A3B8] leading-relaxed">
            {patch.ai_response_json?.reasoning ||
              'The model generated this patch based on standardized secure coding patterns.'}
          </p>
        </motion.div>
      </div>

      {/* External Scanners Log Card */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ delay: 0.3 }}
        whileHover={{ y: -3, transition: { duration: 0.25 } }}
        className="bg-[#111827] border border-white/[0.08] hover:border-[#18E6A8]/30 rounded-2xl overflow-hidden shadow-[0_8px_32px_rgba(0,0,0,0.3)] transition-all duration-200"
      >
        <div className="p-4 border-b border-white/[0.08] bg-[#151E2D]">
          <h3 className="text-xs font-mono font-bold text-[#94A3B8] uppercase tracking-wider flex items-center gap-2">
            <ServerCrash className="h-4 w-4 text-[#FBBF24]" />
            Backend Verification Logs
          </h3>
        </div>
        <div className="divide-y divide-white/[0.08]">
          <div className="p-4 flex items-center justify-between hover:bg-[#151E2D]/50 transition-colors">
            <div className="flex items-center gap-4">
              {semgrepState === 'passed' ? (
                <CheckCircle2 className="h-5 w-5 text-[#18E6A8]" />
              ) : semgrepState === 'failed' ? (
                <XCircle className="h-5 w-5 text-[#F05B68]" />
              ) : (
                <HelpCircle className="h-5 w-5 text-[#FBBF24]" />
              )}
              <div>
                <h4 className="text-xs font-bold text-[#F8FAFC]">Semgrep Static Analysis</h4>
                <p className="text-xs text-[#94A3B8] font-mono mt-0.5">
                  Verified against configured rule sets on the patched AST.
                </p>
              </div>
            </div>
            {semgrepState === 'passed' ? (
              <span className="text-xs font-mono font-bold text-[#18E6A8] bg-[#18E6A8]/10 border border-[#18E6A8]/20 px-3 py-1 rounded-full">
                0 Issues
              </span>
            ) : semgrepState === 'failed' ? (
              <span className="text-xs font-mono font-bold text-[#F05B68] bg-[#F05B68]/10 border border-[#F05B68]/20 px-3 py-1 rounded-full">
                Failed
              </span>
            ) : (
              <span className="text-xs font-mono font-bold text-[#FBBF24] bg-[#FBBF24]/10 border border-[#FBBF24]/20 px-3 py-1 rounded-full">
                Not Run
              </span>
            )}
          </div>

          <div className="p-4 flex items-center justify-between hover:bg-[#151E2D]/50 transition-colors">
            <div className="flex items-center gap-4">
              {banditState === 'passed' ? (
                <CheckCircle2 className="h-5 w-5 text-[#18E6A8]" />
              ) : banditState === 'failed' ? (
                <XCircle className="h-5 w-5 text-[#F05B68]" />
              ) : (
                <HelpCircle className="h-5 w-5 text-[#FBBF24]" />
              )}
              <div>
                <h4 className="text-xs font-bold text-[#F8FAFC]">Bandit AST Analyzer</h4>
                <p className="text-xs text-[#94A3B8] font-mono mt-0.5">
                  Verified Python AST security constraints.
                </p>
              </div>
            </div>
            {banditState === 'passed' ? (
              <span className="text-xs font-mono font-bold text-[#18E6A8] bg-[#18E6A8]/10 border border-[#18E6A8]/20 px-3 py-1 rounded-full">
                0 Warnings
              </span>
            ) : banditState === 'failed' ? (
              <span className="text-xs font-mono font-bold text-[#F05B68] bg-[#F05B68]/10 border border-[#F05B68]/20 px-3 py-1 rounded-full">
                Failed
              </span>
            ) : (
              <span className="text-xs font-mono font-bold text-[#FBBF24] bg-[#FBBF24]/10 border border-[#FBBF24]/20 px-3 py-1 rounded-full">
                Not Run
              </span>
            )}
          </div>

          <div className="p-4 flex items-center justify-between hover:bg-[#151E2D]/50 transition-colors">
            <div className="flex items-center gap-4">
              {syntaxState === 'passed' ? (
                <CheckCircle2 className="h-5 w-5 text-[#18E6A8]" />
              ) : syntaxState === 'failed' ? (
                <XCircle className="h-5 w-5 text-[#F05B68]" />
              ) : (
                <HelpCircle className="h-5 w-5 text-[#FBBF24]" />
              )}
              <div>
                <h4 className="text-xs font-bold text-[#F8FAFC]">Syntax Compilation Check</h4>
                <p className="text-xs text-[#94A3B8] font-mono mt-0.5">
                  Parsed via python AST module to ensure code compiles cleanly.
                </p>
              </div>
            </div>
            {syntaxState === 'passed' ? (
              <span className="text-xs font-mono font-bold text-[#18E6A8] bg-[#18E6A8]/10 border border-[#18E6A8]/20 px-3 py-1 rounded-full">
                Passed
              </span>
            ) : syntaxState === 'failed' ? (
              <span className="text-xs font-mono font-bold text-[#F05B68] bg-[#F05B68]/10 border border-[#F05B68]/20 px-3 py-1 rounded-full">
                SyntaxError
              </span>
            ) : (
              <span className="text-xs font-mono font-bold text-[#FBBF24] bg-[#FBBF24]/10 border border-[#FBBF24]/20 px-3 py-1 rounded-full">
                Not Run
              </span>
            )}
          </div>
        </div>
      </motion.div>

      {checks.length > 0 && (
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.35 }}
          className="bg-[#111827] border border-white/[0.08] rounded-2xl overflow-hidden shadow-[0_8px_32px_rgba(0,0,0,0.3)]"
        >
          <div className="p-4 border-b border-white/[0.08] bg-[#151E2D]">
            <h3 className="text-xs font-mono font-bold text-[#94A3B8] uppercase tracking-wider">
              Isolated Worktree Command Evidence
            </h3>
          </div>
          <div className="divide-y divide-white/[0.08] font-mono text-xs">
            {checks.map((chk, idx) => (
              <div key={idx} className="p-4 space-y-2">
                <div className="flex items-center justify-between gap-3">
                  <span className="font-bold text-[#F8FAFC]">{chk.name}</span>
                  <span
                    className={`px-2.5 py-0.5 rounded-full font-bold ${
                      chk.status === 'PASSED'
                        ? 'text-[#18E6A8] bg-[#18E6A8]/10 border border-[#18E6A8]/20'
                        : chk.status === 'FAILED'
                        ? 'text-[#F05B68] bg-[#F05B68]/10 border border-[#F05B68]/20'
                        : 'text-[#FBBF24] bg-[#FBBF24]/10 border border-[#FBBF24]/20'
                    }`}
                  >
                    {chk.status}{chk.exit_code !== null && chk.exit_code !== undefined ? ` (exit ${chk.exit_code})` : ''}
                  </span>
                </div>
                <div className="text-[#94A3B8]">$ {chk.command}</div>
                {chk.output && (
                  <pre className="p-3 bg-[#070B16] border border-white/[0.06] rounded-xl text-[11px] text-[#CBD5E1] whitespace-pre-wrap overflow-x-auto">
                    {chk.output}
                  </pre>
                )}
              </div>
            ))}
          </div>
        </motion.div>
      )}
    </div>
  );
};
