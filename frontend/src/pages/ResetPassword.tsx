import React, { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { Check, CheckCircle2, Eye, EyeOff, KeyRound, Loader2 } from 'lucide-react';
import { authService, extractApiError } from '../services/authService';
import {
  evaluatePasswordStrength,
  validateConfirmPassword,
  validatePassword,
} from '../utils/authValidation';

export const ResetPasswordPage = () => {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();

  const initialToken = searchParams.get('token') || '';
  const [token, setToken] = useState(initialToken);
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<{
    token?: string;
    new_password?: string;
    confirm_password?: string;
  }>({});
  const [serverError, setServerError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  const strength = evaluatePasswordStrength(newPassword);

  const validateAll = (): boolean => {
    const errors: typeof fieldErrors = {};
    if (!token.trim()) errors.token = 'Reset token is missing or invalid.';
    const passwordErr = validatePassword(newPassword);
    const confirmErr = validateConfirmPassword(newPassword, confirmPassword);
    if (passwordErr) errors.new_password = passwordErr;
    if (confirmErr) errors.confirm_password = confirmErr;
    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setServerError(null);

    if (!validateAll()) {
      return;
    }

    setIsLoading(true);
    try {
      const response = await authService.confirmPasswordReset({
        token: token.trim(),
        new_password: newPassword,
        confirm_password: confirmPassword,
      });
      setSuccessMessage(response.message);
    } catch (error) {
      const parsed = extractApiError(error, 'Reset token is invalid or has expired.');
      setServerError(parsed.message);
    } finally {
      setIsLoading(false);
    }
  };

  if (successMessage) {
    return (
      <div className="w-full text-center space-y-5">
        <div className="flex justify-center">
          <div className="p-3 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/25">
            <CheckCircle2 className="h-10 w-10 text-[#10B981]" />
          </div>
        </div>
        <div>
          <h2 className="text-lg font-semibold text-[#F8FAFC]">Password Updated</h2>
          <p className="mt-2 text-xs text-[#94A3B8]">{successMessage}</p>
        </div>
        <button
          type="button"
          onClick={() =>
            navigate('/login', {
              replace: true,
              state: { message: 'Password updated successfully. Sign in with your new password.' },
            })
          }
          className="w-full py-2.5 px-4 rounded-xl text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] transition-colors"
        >
          Sign In with New Password
        </button>
      </div>
    );
  }

  return (
    <div className="w-full">
      <div className="flex flex-col items-center mb-6 text-center">
        <div className="p-2.5 rounded-2xl bg-[#10B981]/10 border border-[#10B981]/20 mb-3">
          <KeyRound className="h-9 w-9 text-[#10B981]" />
        </div>
        <h2 className="text-lg font-semibold text-[#F8FAFC]">Set New Password</h2>
        <p className="mt-1 text-xs text-[#94A3B8]">
          Choose a strong password that meets enterprise security requirements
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

      <form className="space-y-4" onSubmit={handleSubmit} noValidate>
        {!initialToken && (
          <div>
            <label htmlFor="reset-token" className="block text-xs font-medium text-[#94A3B8]">
              Reset token
            </label>
            <input
              id="reset-token"
              type="text"
              value={token}
              onChange={(e) => {
                setToken(e.target.value);
                if (fieldErrors.token) setFieldErrors((prev) => ({ ...prev, token: undefined }));
              }}
              className="mt-1.5 appearance-none block w-full px-3.5 py-2.5 border border-[#243244] rounded-xl bg-[#0F172A] text-[#F8FAFC] text-xs font-mono focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60"
              placeholder="Paste your password reset token"
            />
            {fieldErrors.token && <p className="mt-1 text-xs text-red-400">{fieldErrors.token}</p>}
          </div>
        )}

        <div>
          <label htmlFor="reset-new-password" className="block text-xs font-medium text-[#94A3B8]">
            New password
          </label>
          <div className="mt-1.5 relative">
            <input
              id="reset-new-password"
              type={showPassword ? 'text' : 'password'}
              autoComplete="new-password"
              required
              value={newPassword}
              onChange={(e) => {
                setNewPassword(e.target.value);
                if (fieldErrors.new_password) {
                  setFieldErrors((prev) => ({ ...prev, new_password: undefined }));
                }
              }}
              className="appearance-none block w-full pl-3.5 pr-10 py-2.5 border border-[#243244] rounded-xl bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs font-mono focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60"
              placeholder="Min. 10 characters"
            />
            <button
              type="button"
              onClick={() => setShowPassword((prev) => !prev)}
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              className="absolute inset-y-0 right-0 flex items-center pr-3 text-[#94A3B8] hover:text-[#F8FAFC]"
            >
              {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          </div>
          {fieldErrors.new_password && (
            <p className="mt-1 text-xs text-red-400">{fieldErrors.new_password}</p>
          )}
          {newPassword.length > 0 && (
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
            htmlFor="reset-confirm-password"
            className="block text-xs font-medium text-[#94A3B8]"
          >
            Confirm new password
          </label>
          <div className="mt-1.5 relative">
            <input
              id="reset-confirm-password"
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
              className="appearance-none block w-full pl-3.5 pr-10 py-2.5 border border-[#243244] rounded-xl bg-[#0F172A] text-[#F8FAFC] text-sm sm:text-xs font-mono focus:outline-none focus:ring-1 focus:ring-[#10B981]/40 focus:border-[#10B981]/60"
              placeholder="Re-enter new password"
            />
            <button
              type="button"
              onClick={() => setShowConfirmPassword((prev) => !prev)}
              aria-label={showConfirmPassword ? 'Hide confirm password' : 'Show confirm password'}
              className="absolute inset-y-0 right-0 flex items-center pr-3 text-[#94A3B8] hover:text-[#F8FAFC]"
            >
              {showConfirmPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          </div>
          {fieldErrors.confirm_password && (
            <p className="mt-1 text-xs text-red-400">{fieldErrors.confirm_password}</p>
          )}
        </div>

        <button
          type="submit"
          disabled={isLoading}
          className="w-full flex items-center justify-center gap-2 py-2.5 px-4 rounded-xl text-xs font-semibold text-slate-950 bg-[#10B981] hover:bg-[#34D399] disabled:opacity-50 transition-all"
        >
          {isLoading ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>Updating Password...</span>
            </>
          ) : (
            <span>Update Password</span>
          )}
        </button>
      </form>

      <div className="mt-6 pt-5 border-t border-white/[0.06] text-center">
        <Link to="/forgot-password" className="text-xs text-[#10B981] hover:text-[#34D399]">
          Request a new reset link
        </Link>
      </div>
    </div>
  );
};
