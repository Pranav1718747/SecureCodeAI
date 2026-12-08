import { AxiosError } from 'axios';
import {
  authApi,
  clearAuthStorage,
  hasActiveSessionHint,
  refreshAccessToken,
  setAccessToken,
  setSessionRefreshFallback,
} from './api';
import {
  ApiActionResponse,
  LoginCredentials,
  PasswordResetConfirmPayload,
  PasswordResetRequestPayload,
  RegisterPayload,
  RegisterResponse,
  ResendVerificationPayload,
  TokenResponse,
  User,
  VerifyEmailPayload,
} from '../types/auth';

export interface ParsedApiError {
  message: string;
  fieldErrors: Record<string, string>;
  code?: string;
}

export const extractApiError = (error: unknown, fallback = 'Request failed. Please try again.'): ParsedApiError => {
  const axiosErr = error as AxiosError<Record<string, unknown>>;
  const data = axiosErr?.response?.data;
  const fieldErrors: Record<string, string> = {};

  if (!data || typeof data !== 'object') {
    if (!axiosErr?.response) {
      return {
        message: 'Unable to reach the SecureCode AI server. Please check your connection and try again.',
        fieldErrors,
      };
    }
    return { message: fallback, fieldErrors };
  }

  // Handle wrapped exception handler shape: { error: { code, message, details } }
  const wrappedError = data.error as Record<string, unknown> | undefined;
  if (wrappedError && typeof wrappedError === 'object') {
    const details = wrappedError.details as Record<string, unknown> | undefined;
    if (details && typeof details === 'object') {
      Object.entries(details).forEach(([key, value]) => {
        if (Array.isArray(value) && value.length > 0) {
          fieldErrors[key] = String(value[0]);
        } else if (typeof value === 'string') {
          fieldErrors[key] = value;
        }
      });
    }
    const firstFieldMsg = Object.values(fieldErrors)[0];
    return {
      message: firstFieldMsg || (typeof wrappedError.message === 'string' ? wrappedError.message : fallback),
      fieldErrors,
      code: typeof wrappedError.code === 'string' ? wrappedError.code : undefined,
    };
  }

  if (typeof data.detail === 'string') {
    return { message: data.detail, fieldErrors };
  }
  if (typeof data.message === 'string') {
    return { message: data.message, fieldErrors };
  }

  Object.entries(data).forEach(([key, value]) => {
    if (Array.isArray(value) && value.length > 0) {
      fieldErrors[key] = String(value[0]);
    } else if (typeof value === 'string') {
      fieldErrors[key] = value;
    }
  });

  const nonField = fieldErrors.non_field_errors || fieldErrors.detail || Object.values(fieldErrors)[0];
  return {
    message: nonField || fallback,
    fieldErrors,
  };
};

export const authService = {
  login: async (credentials: LoginCredentials): Promise<TokenResponse> => {
    const response = await authApi.post<TokenResponse>('/login/', credentials);
    if (response.data.access) {
      setAccessToken(response.data.access);
    }
    if (response.data.refresh) {
      setSessionRefreshFallback(response.data.refresh);
    }
    return response.data;
  },

  register: async (payload: RegisterPayload): Promise<RegisterResponse> => {
    const response = await authApi.post<RegisterResponse>('/register/', payload);
    if (response.data.access) {
      setAccessToken(response.data.access);
    }
    if (response.data.refresh) {
      setSessionRefreshFallback(response.data.refresh);
    }
    return response.data;
  },

  getProfile: async (): Promise<User> => {
    const response = await authApi.get<User>('/me/');
    return response.data;
  },

  restoreSession: async (): Promise<User | null> => {
    if (!hasActiveSessionHint()) {
      return null;
    }
    const access = await refreshAccessToken();
    if (!access) {
      return null;
    }
    try {
      const response = await authApi.get<User>('/me/');
      return response.data;
    } catch {
      clearAuthStorage();
      return null;
    }
  },

  requestPasswordReset: async (payload: PasswordResetRequestPayload): Promise<ApiActionResponse> => {
    const response = await authApi.post<ApiActionResponse>('/password-reset/', payload);
    return response.data;
  },

  confirmPasswordReset: async (payload: PasswordResetConfirmPayload): Promise<ApiActionResponse> => {
    const response = await authApi.post<ApiActionResponse>('/password-reset/confirm/', payload);
    return response.data;
  },

  verifyEmail: async (payload: VerifyEmailPayload): Promise<ApiActionResponse> => {
    const response = await authApi.post<ApiActionResponse>('/verify-email/', payload);
    return response.data;
  },

  resendVerification: async (payload: ResendVerificationPayload): Promise<ApiActionResponse> => {
    const response = await authApi.post<ApiActionResponse>('/resend-verification/', payload);
    return response.data;
  },

  logout: async (): Promise<void> => {
    try {
      let fallbackRefresh: string | null = null;
      try {
        fallbackRefresh = sessionStorage.getItem('scai_session_refresh');
      } catch {
        fallbackRefresh = null;
      }
      await authApi.post('/logout/', fallbackRefresh ? { refresh: fallbackRefresh } : {});
    } catch {
      // Clear local session even if backend logout fails.
    } finally {
      clearAuthStorage();
    }
  },
};
