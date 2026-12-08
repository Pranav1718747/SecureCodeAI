import React, { useEffect, useState } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import { Link, useNavigate } from 'react-router-dom';
import { Check, Eye, EyeOff, Loader2, ShieldCheck, X } from 'lucide-react';
import { clearError, registerUser } from '../store/authSlice';
import { AppDispatch, RootState } from '../store';
import { RegisterResponse } from '../types/auth';
import {
  evaluatePasswordStrength,
  validateConfirmPassword,
  validateEmail,
  validateFullName,
  validatePassword,
} from '../utils/authValidation';

interface RegisterFieldErrors {
  full_name?: string;
  email?: string;
  password?: string;
  confirm_password?: string;
  terms?: string;
}

export const RegisterPage = () => {
  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [acceptedTerms, setAcceptedTerms] = useState(false);
  const [showTermsModal, setShowTermsModal] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<RegisterFieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [verificationResult, setVerificationResult] = useState<RegisterResponse | null>(null);

  const dispatch = useDispatch<AppDispatch>();
  const navigate = useNavigate();
  const { isLoading } = useSelector((state: RootState) => state.auth);

  useEffect(() => {
    dispatch(clearError());
  }, [dispatch]);

  const strength = evaluatePasswordStrength(password);

  const validateAll = (): boolean => {
    const errors: RegisterFieldErrors = {};
    const nameError = validateFullName(fullName);
    const emailError = validateEmail(email);
    const passwordError = validatePassword(password);
    const confirmError = validateConfirmPassword(password, confirmPassword);

    if (nameError) errors.full_name = nameError;
    if (emailError) errors.email = emailError;
    if (passwordError) errors.password = passwordError;
    if (confirmError) errors.confirm_password = confirmError;
    if (!acceptedTerms) errors.terms = 'You must accept the Terms and Conditions to create an account.';

    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);
    dispatch(clearError());

    if (!validateAll()) {
      return;
    }

    const resultAction = await dispatch(
      registerUser({
        full_name: fullName.trim(),
        email: email.trim().toLowerCase(),
        password,
        confirm_password: confirmPassword,
      })
    );

    if (registerUser.fulfilled.match(resultAction)) {
      const data = resultAction.payload;
      if (data.requires_verification || !data.access) {
        setVerificationResult(data);
      } else {
        navigate('/dashboard', { replace: true });
      }
      return;
    }

    const rejected = resultAction.payload as
      | { message?: string; fieldErrors?: Record<string, string> }
      | undefined;

    if (rejected?.fieldErrors) {
      setFieldErrors((prev) => ({
        ...prev,
        full_name: rejected.fieldErrors?.full_name || prev.full_name,
        email: rejected.fieldErrors?.email || prev.email,
        password: rejected.fieldErrors?.password || prev.password,
        confirm_password: rejected.fieldErrors?.confirm_password || prev.confirm_password,
      }));
    }
    setFormError(rejected?.message || 'Unable to create account. Please verify your details.');
  };

  if (verificationResult) {
    return (
      <div className="w-full text-center space-y-5">
        <div className="flex justify-center">
          <div className="p-3 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/25">
            <ShieldCheck className="h-10 w-10 text-[#10B981]" />
          </div>
        </div>
        <div>
          <h2 className="text-lg font-semibold text-[#F8FAFC]">Account Created</h2>
          <p className="mt-2 text-xs text-[#94A3B8] leading-relaxed">
            {verificationResult.message}
          </p>
        </div>

        {!verificationResult.email_configured && (
          <div className="bg-amber-500/10 border border-amber-500/20 text-amber-300 px-4 py-3 rounded-xl text-xs font-mono text-left">
            Email delivery is not configured in this environment. Contact your administrator or configure SMTP settings before enforcing email verification.
          </div>
        )}

        <div className="flex flex-col gap-2.5 pt-2">
          <Link
            to="/login"
            state={{ email: verificationResult.user.email }}
            className="w-full inline-flex justify-center py-2.5 px-4 rounded-xl text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] transition-colors"
          >
            Continue to Sign In
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="w-full">
      <div className="flex flex-col items-center mb-6 text-center">
        <div className="p-2.5 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/20 mb-3">
          <ShieldCheck className="h-9 w-9 text-[#10B981]" />
        </div>
        <h2 className="text-lg font-semibold text-[#F8FAFC]">Create Account</h2>
        <p className="mt-1 text-xs text-[#94A3B8]">
          Provision an isolated SecureCode AI workspace
        </p>
      </div>

      {formError && (
        <div
          role="alert"
          className="bg-red-500/10 border border-red-500/25 text-red-400 px-4 py-3 rounded-xl mb-5 text-xs font-mono"
        >
          {formError}
        </div>
      )}

      <form className="space-y-4" onSubmit={handleSubmit} noValidate>
        <div>
          <label htmlFor="register-full-name" className="block text-xs font-medium text-[#94A3B8]">
            Full name
          </label>
          <input
            id="register-full-name"
            name="full_name"
            type="text"
            autoComplete="name"
            required
            value={fullName}
            onChange={(e) => {
              setFullName(e.target.value);
              if (fieldErrors.full_name) setFieldErrors((prev) => ({ ...prev, full_name: undefined }));
            }}
            aria-invalid={Boolean(fieldErrors.full_name)}
            className="mt-1.5 appearance-none block w-full px-3.5 py-2.5 border border-[#243244] rounded-xl shadow-sm placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60 bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs transition-colors"
            placeholder="Alex Morgan"
          />
          {fieldErrors.full_name && (
            <p className="mt-1 text-xs text-red-400">{fieldErrors.full_name}</p>
          )}
        </div>

        <div>
          <label htmlFor="register-email" className="block text-xs font-medium text-[#94A3B8]">
            Email address
          </label>
          <input
            id="register-email"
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
            className="mt-1.5 appearance-none block w-full px-3.5 py-2.5 border border-[#243244] rounded-xl shadow-sm placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60 bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs transition-colors font-mono"
            placeholder="alex@company.com"
          />
          {fieldErrors.email && (
            <p className="mt-1 text-xs text-red-400">{fieldErrors.email}</p>
          )}
        </div>

        <div>
          <label htmlFor="register-password" className="block text-xs font-medium text-[#94A3B8]">
            Password
          </label>
          <div className="mt-1.5 relative">
            <input
              id="register-password"
              name="password"
              type={showPassword ? 'text' : 'password'}
              autoComplete="new-password"
              required
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
                if (fieldErrors.password) setFieldErrors((prev) => ({ ...prev, password: undefined }));
              }}
              aria-invalid={Boolean(fieldErrors.password)}
              className="appearance-none block w-full pl-3.5 pr-10 py-2.5 border border-[#243244] rounded-xl shadow-sm placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60 bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs transition-colors font-mono"
              placeholder="Min. 10 characters"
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
            <p className="mt-1 text-xs text-red-400">{fieldErrors.password}</p>
          )}

          {password.length > 0 && (
            <ul className="mt-2 grid grid-cols-2 gap-1.5 text-[11px] font-mono">
              {[
                { ok: strength.minLength, label: '10+ characters' },
                { ok: strength.hasUppercase, label: 'Uppercase letter' },
                { ok: strength.hasLowercase, label: 'Lowercase letter' },
                { ok: strength.hasDigit, label: 'Number' },
                { ok: strength.hasSpecial, label: 'Special symbol' },
              ].map((rule) => (
                <li
                  key={rule.label}
                  className={`flex items-center gap-1.5 ${
                    rule.ok ? 'text-[#10B981]' : 'text-[#94A3B8]'
                  }`}
                >
                  <Check className={`h-3 w-3 ${rule.ok ? 'opacity-100' : 'opacity-30'}`} />
                  <span>{rule.label}</span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div>
          <label
            htmlFor="register-confirm-password"
            className="block text-xs font-medium text-[#94A3B8]"
          >
            Confirm password
          </label>
          <div className="mt-1.5 relative">
            <input
              id="register-confirm-password"
              name="confirm_password"
              type={showConfirmPassword ? 'text' : 'password'}
              autoComplete="new-password"
              required
              value={confirmPassword}
              onChange={(e) => {
                setConfirmPassword(e.target.value);
                if (fieldErrors.confirm_password) {
                  setFieldErrors((prev) => ({ ...prev, confirm_password: undefined }));
                }
              }}
              aria-invalid={Boolean(fieldErrors.confirm_password)}
              className="appearance-none block w-full pl-3.5 pr-10 py-2.5 border border-[#243244] rounded-xl shadow-sm placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60 bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs transition-colors font-mono"
              placeholder="Re-enter password"
            />
            <button
              type="button"
              onClick={() => setShowConfirmPassword((prev) => !prev)}
              aria-label={showConfirmPassword ? 'Hide confirm password' : 'Show confirm password'}
              className="absolute inset-y-0 right-0 flex items-center pr-3 text-[#94A3B8] hover:text-[#F8FAFC] focus:outline-none"
            >
              {showConfirmPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          </div>
          {fieldErrors.confirm_password && (
            <p className="mt-1 text-xs text-red-400">{fieldErrors.confirm_password}</p>
          )}
        </div>

        <div>
          <label className="flex items-start gap-2.5 text-xs text-[#94A3B8] cursor-pointer select-none">
            <input
              id="register-terms"
              type="checkbox"
              checked={acceptedTerms}
              onChange={(e) => {
                setAcceptedTerms(e.target.checked);
                if (fieldErrors.terms) setFieldErrors((prev) => ({ ...prev, terms: undefined }));
              }}
              className="mt-0.5 h-4 w-4 rounded border-[#243244] bg-[#0F172A] text-[#10B981] focus:ring-[#10B981]/40 focus:ring-offset-[#111827]"
            />
            <span>
              I agree to the{' '}
              <button
                type="button"
                onClick={() => setShowTermsModal(true)}
                className="text-[#10B981] hover:text-[#34D399] underline font-medium"
              >
                Terms and Conditions
              </button>{' '}
              and acceptable security scanning policy.
            </span>
          </label>
          {fieldErrors.terms && (
            <p className="mt-1 text-xs text-red-400">{fieldErrors.terms}</p>
          )}
        </div>

        <button
          type="submit"
          disabled={isLoading}
          className="w-full flex items-center justify-center gap-2 py-2.5 px-4 border border-transparent rounded-xl shadow-sm text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-[#10B981] focus:ring-offset-[#09111F] disabled:opacity-50 disabled:cursor-not-allowed transition-all"
        >
          {isLoading ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>Creating Account...</span>
            </>
          ) : (
            <span>Create Account</span>
          )}
        </button>
      </form>

      <div className="mt-6 pt-5 border-t border-white/[0.06] text-center">
        <p className="text-xs text-[#94A3B8]">
          Already have an account?{' '}
          <Link
            to="/login"
            className="text-[#10B981] hover:text-[#34D399] font-semibold transition-colors"
          >
            Sign In
          </Link>
        </p>
      </div>

      {showTermsModal && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="terms-modal-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 px-4"
        >
          <div className="w-full max-w-md bg-[#111827] border border-white/10 rounded-2xl p-6 shadow-2xl">
            <div className="flex items-center justify-between mb-4">
              <h3 id="terms-modal-title" className="text-sm font-semibold text-[#F8FAFC]">
                SecureCode AI Terms & Acceptable Use
              </h3>
              <button
                type="button"
                onClick={() => setShowTermsModal(false)}
                aria-label="Close terms dialog"
                className="text-[#94A3B8] hover:text-[#F8FAFC]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-2.5 text-xs text-[#94A3B8] leading-relaxed max-h-64 overflow-y-auto pr-1">
              <p>
                By creating an account, you confirm that you will only scan repositories and codebases you own or are explicitly authorized to assess.
              </p>
              <p>
                All newly registered workspaces are isolated to your personal organization and logged for security audit compliance.
              </p>
              <p>
                Detected credentials and secrets are masked before telemetry persistence or AI analysis.
              </p>
            </div>
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => {
                  setAcceptedTerms(true);
                  setFieldErrors((prev) => ({ ...prev, terms: undefined }));
                  setShowTermsModal(false);
                }}
                className="px-4 py-2 rounded-xl text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399]"
              >
                Accept Terms
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
