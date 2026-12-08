import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, KeyRound, Loader2, MailCheck } from 'lucide-react';
import { authService, extractApiError } from '../services/authService';
import { ApiActionResponse } from '../types/auth';
import { validateEmail } from '../utils/authValidation';

export const ForgotPasswordPage = () => {
  const [email, setEmail] = useState('');
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [serverError, setServerError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [result, setResult] = useState<ApiActionResponse | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setServerError(null);
    const emailErr = validateEmail(email);
    if (emailErr) {
      setFieldError(emailErr);
      return;
    }

    setIsLoading(true);
    try {
      const response = await authService.requestPasswordReset({
        email: email.trim().toLowerCase(),
      });
      setResult(response);
    } catch (error) {
      const parsed = extractApiError(error, 'Unable to process password reset request.');
      setServerError(parsed.message);
    } finally {
      setIsLoading(false);
    }
  };

  if (result) {
    return (
      <div className="w-full text-center space-y-5">
        <div className="flex justify-center">
          <div className="p-3 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/20">
            <MailCheck className="h-9 w-9 text-[#10B981]" />
          </div>
        </div>
        <div>
          <h2 className="text-lg font-semibold text-[#F8FAFC]">Check Your Email</h2>
          <p className="mt-2 text-xs text-[#94A3B8] leading-relaxed">{result.message}</p>
        </div>

        {result.email_configured === false && (
          <div className="bg-amber-500/10 border border-amber-500/20 text-amber-300 px-4 py-3 rounded-xl text-xs font-mono text-left">
            Outgoing email delivery is not configured in this deployment. Password reset emails cannot be sent until SMTP environment variables are configured.
          </div>
        )}

        <div className="pt-2 space-y-3">
          <Link
            to="/login"
            className="w-full inline-flex items-center justify-center gap-2 py-2.5 px-4 rounded-xl text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] transition-colors"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Back to Sign In</span>
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="w-full">
      <div className="flex flex-col items-center mb-6 text-center">
        <div className="p-2.5 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/20 mb-3">
          <KeyRound className="h-9 w-9 text-[#10B981]" />
        </div>
        <h2 className="text-lg font-semibold text-[#F8FAFC]">Reset Your Password</h2>
        <p className="mt-1 text-xs text-[#94A3B8]">
          Enter your email address to receive a single-use password reset link
        </p>
      </div>

      {serverError && (
        <div
          role="alert"
          className="bg-red-500/10 border border-red-500/25 text-red-400 px-4 py-3 rounded-xl mb-5 text-xs font-mono"
        >
          {serverError}
        </div>
      )}

      <form className="space-y-5" onSubmit={handleSubmit} noValidate>
        <div>
          <label htmlFor="forgot-email" className="block text-xs font-medium text-[#94A3B8]">
            Email address
          </label>
          <input
            id="forgot-email"
            name="email"
            type="email"
            autoComplete="email"
            required
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
              if (fieldError) setFieldError(null);
            }}
            aria-invalid={Boolean(fieldError)}
            className="mt-1.5 appearance-none block w-full px-3.5 py-2.5 border border-[#243244] rounded-xl shadow-sm placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60 bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs transition-colors font-mono"
            placeholder="analyst@securecode-ai.com"
          />
          {fieldError && <p className="mt-1.5 text-xs text-red-400">{fieldError}</p>}
        </div>

        <button
          type="submit"
          disabled={isLoading}
          className="w-full flex items-center justify-center gap-2 py-2.5 px-4 border border-transparent rounded-xl shadow-sm text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-[#10B981] focus:ring-offset-[#09111F] disabled:opacity-50 disabled:cursor-not-allowed transition-all"
        >
          {isLoading ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>Sending Reset Link...</span>
            </>
          ) : (
            <span>Send Reset Link</span>
          )}
        </button>
      </form>

      <div className="mt-6 pt-5 border-t border-white/[0.06] text-center">
        <Link
          to="/login"
          className="inline-flex items-center gap-1.5 text-xs text-[#94A3B8] hover:text-[#F8FAFC] transition-colors"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>Back to Sign In</span>
        </Link>
      </div>
    </div>
  );
};
