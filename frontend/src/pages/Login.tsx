import React, { useEffect, useState } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { Eye, EyeOff, Loader2, Shield } from 'lucide-react';
import { login, clearError } from '../store/authSlice';
import { AppDispatch, RootState } from '../store';
import { authService } from '../services/authService';
import { validateEmail } from '../utils/authValidation';

export const LoginPage = () => {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [rememberMe, setRememberMe] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<{ email?: string; password?: string }>({});
  const [resendStatus, setResendStatus] = useState<string | null>(null);
  const [resending, setResending] = useState(false);

  const dispatch = useDispatch<AppDispatch>();
  const navigate = useNavigate();
  const location = useLocation();
  const { isLoading, error } = useSelector((state: RootState) => state.auth);

  const locationState = location.state as { message?: string; email?: string } | null;

  useEffect(() => {
    dispatch(clearError());
    if (locationState?.email) {
      setEmail(locationState.email);
    }
  }, [dispatch, locationState?.email]);

  const validateForm = (): boolean => {
    const errors: { email?: string; password?: string } = {};
    const emailError = validateEmail(email);
    if (emailError) errors.email = emailError;
    if (!password) errors.password = 'Password is required.';
    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    dispatch(clearError());
    setResendStatus(null);

    if (!validateForm()) {
      return;
    }

    const resultAction = await dispatch(
      login({ email: email.trim().toLowerCase(), password, remember_me: rememberMe })
    );

    if (login.fulfilled.match(resultAction)) {
      navigate('/dashboard', { replace: true });
    }
  };

  const handleResendVerification = async () => {
    const emailError = validateEmail(email);
    if (emailError) {
      setFieldErrors((prev) => ({ ...prev, email: emailError }));
      return;
    }
    setResending(true);
    setResendStatus(null);
    try {
      const res = await authService.resendVerification({ email: email.trim().toLowerCase() });
      setResendStatus(res.message);
    } catch {
      setResendStatus('Unable to resend verification email right now. Please try again shortly.');
    } finally {
      setResending(false);
    }
  };

  const showResendOption = Boolean(error && error.toLowerCase().includes('verify your email'));

  return (
    <div className="w-full">
      <div className="flex flex-col items-center mb-6 text-center">
        <div className="p-2.5 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/20 mb-3">
          <Shield className="h-9 w-9 text-[#10B981]" />
        </div>
        <h2 className="text-lg font-semibold text-[#F8FAFC]">
          Sign in to Enterprise SOC
        </h2>
        <p className="mt-1 text-xs text-[#94A3B8]">
          Access vulnerability scans, telemetry, and remediation workflows
        </p>
      </div>

      {locationState?.message && !error && (
        <div
          role="status"
          className="bg-emerald-500/10 border border-emerald-500/20 text-emerald-300 px-4 py-3 rounded-xl mb-5 text-xs font-mono"
        >
          {locationState.message}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="bg-red-500/10 border border-red-500/25 text-red-400 px-4 py-3 rounded-xl mb-5 text-xs font-mono space-y-2"
        >
          <p>{error}</p>
          {showResendOption && (
            <button
              type="button"
              onClick={handleResendVerification}
              disabled={resending}
              className="text-[#10B981] hover:text-[#34D399] underline font-sans font-medium disabled:opacity-50"
            >
              {resending ? 'Sending verification link...' : 'Resend verification email'}
            </button>
          )}
        </div>
      )}

      {resendStatus && (
        <div
          role="status"
          className="bg-sky-500/10 border border-sky-500/20 text-sky-300 px-4 py-3 rounded-xl mb-5 text-xs font-mono"
        >
          {resendStatus}
        </div>
      )}

      <form className="space-y-5" onSubmit={handleSubmit} noValidate>
        <div>
          <label htmlFor="login-email" className="block text-xs font-medium text-[#94A3B8]">
            Email address
          </label>
          <div className="mt-1.5">
            <input
              id="login-email"
              name="email"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
                if (fieldErrors.email) setFieldErrors((prev) => ({ ...prev, email: undefined }));
              }}
              aria-invalid={Boolean(fieldErrors.email)}
              className="appearance-none block w-full px-3.5 py-2.5 border border-[#243244] rounded-xl shadow-sm placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60 bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs transition-colors font-mono"
              placeholder="analyst@securecode-ai.com"
            />
          </div>
          {fieldErrors.email && (
            <p className="mt-1.5 text-xs text-red-400">{fieldErrors.email}</p>
          )}
        </div>

        <div>
          <label htmlFor="login-password" className="block text-xs font-medium text-[#94A3B8]">
            Password
          </label>
          <div className="mt-1.5 relative">
            <input
              id="login-password"
              name="password"
              type={showPassword ? 'text' : 'password'}
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
                if (fieldErrors.password) setFieldErrors((prev) => ({ ...prev, password: undefined }));
              }}
              aria-invalid={Boolean(fieldErrors.password)}
              className="appearance-none block w-full pl-3.5 pr-10 py-2.5 border border-[#243244] rounded-xl shadow-sm placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60 bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs transition-colors font-mono"
              placeholder="••••••••••••"
            />
            <button
              type="button"
              onClick={() => setShowPassword((prev) => !prev)}
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              className="absolute inset-y-0 right-0 flex items-center pr-3 text-[#94A3B8] hover:text-[#F8FAFC] focus:outline-none"
            >
              {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          </div>
          {fieldErrors.password && (
            <p className="mt-1.5 text-xs text-red-400">{fieldErrors.password}</p>
          )}
        </div>

        <div className="flex items-center justify-between gap-2 text-xs">
          <label className="inline-flex items-center gap-2 text-[#94A3B8] cursor-pointer select-none">
            <input
              id="login-remember"
              type="checkbox"
              checked={rememberMe}
              onChange={(e) => setRememberMe(e.target.checked)}
              className="h-4 w-4 rounded border-[#243244] bg-[#0F172A] text-[#10B981] focus:ring-[#10B981]/40 focus:ring-offset-[#111827]"
            />
            <span>Remember me</span>
          </label>

          <Link
            to="/forgot-password"
            className="text-[#10B981] hover:text-[#34D399] font-medium transition-colors"
          >
            Forgot password?
          </Link>
        </div>

        <button
          type="submit"
          disabled={isLoading}
          className="w-full flex items-center justify-center gap-2 py-2.5 px-4 border border-transparent rounded-xl shadow-sm text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-[#10B981] focus:ring-offset-[#09111F] disabled:opacity-50 disabled:cursor-not-allowed transition-all"
        >
          {isLoading ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>Authenticating...</span>
            </>
          ) : (
            <span>Sign in to Enterprise SOC</span>
          )}
        </button>
      </form>

      <div className="mt-6 pt-5 border-t border-white/[0.06] text-center">
        <p className="text-xs text-[#94A3B8]">
          Don&apos;t have an account?{' '}
          <Link
            to="/register"
            className="text-[#10B981] hover:text-[#34D399] font-semibold transition-colors"
          >
            Create Account
          </Link>
        </p>
      </div>
    </div>
  );
};
