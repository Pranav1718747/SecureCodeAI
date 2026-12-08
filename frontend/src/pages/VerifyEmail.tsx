import React, { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { AlertTriangle, CheckCircle2, Loader2, Mail } from 'lucide-react';
import { authService, extractApiError } from '../services/authService';
import { validateEmail } from '../utils/authValidation';

export const VerifyEmailPage = () => {
  const [searchParams] = useSearchParams();
  const token = searchParams.get('token') || '';

  const [status, setStatus] = useState<'idle' | 'verifying' | 'verified' | 'error'>(
    token ? 'verifying' : 'idle'
  );
  const [message, setMessage] = useState<string>('');
  const [resendEmail, setResendEmail] = useState('');
  const [resendError, setResendError] = useState<string | null>(null);
  const [resendInfo, setResendInfo] = useState<string | null>(null);
  const [resending, setResending] = useState(false);

  useEffect(() => {
    if (!token) return;

    let cancelled = false;
    setStatus('verifying');

    authService
      .verifyEmail({ token })
      .then((res) => {
        if (cancelled) return;
        setStatus('verified');
        setMessage(res.message);
      })
      .catch((error) => {
        if (cancelled) return;
        const parsed = extractApiError(error, 'Verification token is invalid or has expired.');
        setStatus('error');
        setMessage(parsed.message);
      });

    return () => {
      cancelled = true;
    };
  }, [token]);

  const handleResend = async (e: React.FormEvent) => {
    e.preventDefault();
    setResendError(null);
    setResendInfo(null);

    const emailErr = validateEmail(resendEmail);
    if (emailErr) {
      setResendError(emailErr);
      return;
    }

    setResending(true);
    try {
      const res = await authService.resendVerification({
        email: resendEmail.trim().toLowerCase(),
      });
      setResendInfo(res.message);
    } catch (error) {
      const parsed = extractApiError(error, 'Unable to resend verification email.');
      setResendError(parsed.message);
    } finally {
      setResending(false);
    }
  };

  return (
    <div className="w-full text-center space-y-5">
      {status === 'verifying' && (
        <>
          <div className="flex justify-center">
            <div className="p-3 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/20">
              <Loader2 className="h-9 w-9 text-[#10B981] animate-spin" />
            </div>
          </div>
          <h2 className="text-lg font-semibold text-[#F8FAFC]">Verifying Email Address...</h2>
          <p className="text-xs text-[#94A3B8]">
            Validating your single-use verification token.
          </p>
        </>
      )}

      {status === 'verified' && (
        <>
          <div className="flex justify-center">
            <div className="p-3 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/25">
              <CheckCircle2 className="h-10 w-10 text-[#10B981]" />
            </div>
          </div>
          <h2 className="text-lg font-semibold text-[#F8FAFC]">Email Verified</h2>
          <p className="text-xs text-[#94A3B8]">{message}</p>
          <Link
            to="/login"
            state={{ message: 'Email verified! Sign in to access SecureCode AI.' }}
            className="w-full inline-flex justify-center py-2.5 px-4 rounded-xl text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] transition-colors"
          >
            Continue to Sign In
          </Link>
        </>
      )}

      {(status === 'error' || status === 'idle') && (
        <>
          <div className="flex justify-center">
            <div className="p-3 rounded-2xl bg-amber-500/10 border border-amber-500/20">
              {status === 'error' ? (
                <AlertTriangle className="h-9 w-9 text-amber-400" />
              ) : (
                <Mail className="h-9 w-9 text-[#10B981]" />
              )}
            </div>
          </div>
          <h2 className="text-lg font-semibold text-[#F8FAFC]">
            {status === 'error' ? 'Verification Failed' : 'Verify Your Email'}
          </h2>
          <p className="text-xs text-[#94A3B8]">
            {message || 'Request a fresh verification email if your previous link expired.'}
          </p>

          <form onSubmit={handleResend} className="space-y-3 text-left pt-2" noValidate>
            <label htmlFor="verify-resend-email" className="block text-xs font-medium text-[#94A3B8]">
              Email address
            </label>
            <input
              id="verify-resend-email"
              type="email"
              value={resendEmail}
              onChange={(e) => {
                setResendEmail(e.target.value);
                if (resendError) setResendError(null);
              }}
              className="appearance-none block w-full px-3.5 py-2.5 border border-[#243244] rounded-xl bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs font-mono focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60"
              placeholder="analyst@securecode-ai.com"
            />
            {resendError && <p className="text-xs text-red-400">{resendError}</p>}
            {resendInfo && <p className="text-xs text-[#10B981] font-mono">{resendInfo}</p>}

            <button
              type="submit"
              disabled={resending}
              className="w-full flex items-center justify-center gap-2 py-2.5 px-4 rounded-xl text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] disabled:opacity-50 transition-colors"
            >
              {resending ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>Sending...</span>
                </>
              ) : (
                <span>Resend Verification Email</span>
              )}
            </button>
          </form>

          <div className="pt-2">
            <Link to="/login" className="text-xs text-[#94A3B8] hover:text-[#F8FAFC]">
              Back to Sign In
            </Link>
          </div>
        </>
      )}
    </div>
  );
};
