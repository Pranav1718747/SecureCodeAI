import axios, { AxiosInstance, InternalAxiosRequestConfig } from 'axios';

const rawBaseUrl = (import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
export const API_ROOT = rawBaseUrl;

const SESSION_REFRESH_KEY = 'scai_session_refresh';
const SESSION_AUTH_FLAG = 'scai_session_active';

// Keep short-lived access token in JavaScript memory instead of localStorage.
let inMemoryAccessToken: string | null = null;
let refreshPromise: Promise<string | null> | null = null;

// Clean up any legacy insecure localStorage auth keys.
const purgeLegacyLocalStorage = () => {
  try {
    localStorage.removeItem('access_token');
    localStorage.removeItem('refresh_token');
    localStorage.removeItem('password');
  } catch {
    // Ignore storage access errors in restricted browser contexts.
  }
};

purgeLegacyLocalStorage();

export const getAccessToken = (): string | null => inMemoryAccessToken;

export const setAccessToken = (token: string | null): void => {
  inMemoryAccessToken = token;
  try {
    if (token) {
      sessionStorage.setItem(SESSION_AUTH_FLAG, '1');
    }
  } catch {
    // Ignore storage errors.
  }
};

export const setSessionRefreshFallback = (refreshToken: string | null): void => {
  try {
    if (refreshToken) {
      sessionStorage.setItem(SESSION_REFRESH_KEY, refreshToken);
      sessionStorage.setItem(SESSION_AUTH_FLAG, '1');
    } else {
      sessionStorage.removeItem(SESSION_REFRESH_KEY);
    }
  } catch {
    // Ignore storage errors.
  }
};

export const hasActiveSessionHint = (): boolean => {
  if (inMemoryAccessToken) return true;
  try {
    return (
      sessionStorage.getItem(SESSION_AUTH_FLAG) === '1' ||
      Boolean(sessionStorage.getItem(SESSION_REFRESH_KEY))
    );
  } catch {
    return false;
  }
};

export const clearAuthStorage = (): void => {
  inMemoryAccessToken = null;
  purgeLegacyLocalStorage();
  try {
    sessionStorage.removeItem(SESSION_REFRESH_KEY);
    sessionStorage.removeItem(SESSION_AUTH_FLAG);
  } catch {
    // Ignore storage errors.
  }
};

export const refreshAccessToken = async (): Promise<string | null> => {
  if (refreshPromise) {
    return refreshPromise;
  }

  refreshPromise = (async () => {
    let fallbackRefresh: string | null = null;
    try {
      fallbackRefresh = sessionStorage.getItem(SESSION_REFRESH_KEY);
    } catch {
      fallbackRefresh = null;
    }

    try {
      const payload = fallbackRefresh ? { refresh: fallbackRefresh } : {};
      const res = await axios.post<{ access?: string; refresh?: string }>(
        `${API_ROOT}/api/auth/token/refresh/`,
        payload,
        {
          withCredentials: true,
          headers: { 'Content-Type': 'application/json' },
        }
      );

      if (res.data.access) {
        setAccessToken(res.data.access);
        if (res.data.refresh) {
          setSessionRefreshFallback(res.data.refresh);
        }
        return res.data.access;
      }
      return null;
    } catch {
      clearAuthStorage();
      return null;
    } finally {
      refreshPromise = null;
    }
  })();

  return refreshPromise;
};

const attachInterceptors = (instance: AxiosInstance) => {
  instance.interceptors.request.use(
    (config: InternalAxiosRequestConfig) => {
      const token = getAccessToken();
      if (token && config.headers) {
        config.headers.Authorization = `Bearer ${token}`;
      }
      return config;
    },
    (error) => Promise.reject(error)
  );

  instance.interceptors.response.use(
    (response) => response,
    async (error) => {
      const originalRequest = error.config as InternalAxiosRequestConfig & { _retry?: boolean };

      const requestUrl = originalRequest?.url || '';
      const isAuthCredentialEndpoint =
        requestUrl.includes('/login') ||
        requestUrl.includes('/register') ||
        requestUrl.includes('/token/') ||
        requestUrl.includes('/password-reset') ||
        requestUrl.includes('/verify-email');

      if (
        error.response?.status === 401 &&
        originalRequest &&
        !originalRequest._retry &&
        !isAuthCredentialEndpoint
      ) {
        originalRequest._retry = true;
        const newAccess = await refreshAccessToken();

        if (newAccess) {
          originalRequest.headers.Authorization = `Bearer ${newAccess}`;
          return instance(originalRequest);
        }

        clearAuthStorage();
        const publicPaths = ['/login', '/register', '/forgot-password', '/reset-password', '/verify-email'];
        if (!publicPaths.some((p) => window.location.pathname.startsWith(p))) {
          window.location.href = '/login';
        }
      }

      return Promise.reject(error);
    }
  );
};

// Primary API client for /api/v1 endpoints
const api = axios.create({
  baseURL: `${API_ROOT}/api/v1`,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Auth API client for /api/auth endpoints
export const authApi = axios.create({
  baseURL: `${API_ROOT}/api/auth`,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

attachInterceptors(api);
attachInterceptors(authApi);

export default api;
