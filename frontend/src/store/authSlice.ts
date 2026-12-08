import { createSlice, createAsyncThunk, PayloadAction } from '@reduxjs/toolkit';
import {
  AuthState,
  LoginCredentials,
  RegisterPayload,
  RegisterResponse,
  User,
} from '../types/auth';
import { authService, extractApiError } from '../services/authService';
import { clearAuthStorage, hasActiveSessionHint } from '../services/api';

const initialState: AuthState = {
  user: null,
  isAuthenticated: hasActiveSessionHint(),
  isInitialized: !hasActiveSessionHint(),
  isLoading: false,
  error: null,
};

export const login = createAsyncThunk(
  'auth/login',
  async (credentials: LoginCredentials, { rejectWithValue }) => {
    try {
      const tokens = await authService.login(credentials);
      const user = tokens.user || (await authService.getProfile());
      return user;
    } catch (error) {
      const parsed = extractApiError(error, 'Invalid email or password.');
      return rejectWithValue(parsed.message);
    }
  }
);

export const registerUser = createAsyncThunk<RegisterResponse, RegisterPayload>(
  'auth/register',
  async (payload: RegisterPayload, { rejectWithValue }) => {
    try {
      const response = await authService.register(payload);
      return response;
    } catch (error) {
      const parsed = extractApiError(error, 'Unable to create account. Please verify your details.');
      return rejectWithValue(parsed);
    }
  }
);

export const fetchProfile = createAsyncThunk(
  'auth/fetchProfile',
  async (_, { rejectWithValue }) => {
    try {
      return await authService.getProfile();
    } catch (error) {
      const parsed = extractApiError(error, 'Failed to fetch user profile.');
      return rejectWithValue(parsed.message);
    }
  }
);

export const restoreSession = createAsyncThunk(
  'auth/restoreSession',
  async () => {
    return await authService.restoreSession();
  }
);

const authSlice = createSlice({
  name: 'auth',
  initialState,
  reducers: {
    logout: (state) => {
      state.user = null;
      state.isAuthenticated = false;
      state.isInitialized = true;
      state.error = null;
      void authService.logout();
    },
    clearError: (state) => {
      state.error = null;
    },
    setAuthenticatedUser: (state, action: PayloadAction<User>) => {
      state.user = action.payload;
      state.isAuthenticated = true;
      state.isInitialized = true;
      state.error = null;
    },
  },
  extraReducers: (builder) => {
    builder
      .addCase(login.pending, (state) => {
        state.isLoading = true;
        state.error = null;
      })
      .addCase(login.fulfilled, (state, action) => {
        state.isLoading = false;
        state.isAuthenticated = true;
        state.isInitialized = true;
        state.user = action.payload;
      })
      .addCase(login.rejected, (state, action) => {
        state.isLoading = false;
        state.error = (action.payload as string) || 'Login failed.';
      })
      .addCase(registerUser.pending, (state) => {
        state.isLoading = true;
        state.error = null;
      })
      .addCase(registerUser.fulfilled, (state, action) => {
        state.isLoading = false;
        state.isInitialized = true;
        if (action.payload.access && !action.payload.requires_verification) {
          state.isAuthenticated = true;
          state.user = action.payload.user;
        }
      })
      .addCase(registerUser.rejected, (state, action) => {
        state.isLoading = false;
        const payload = action.payload as { message?: string } | string | undefined;
        state.error = typeof payload === 'string' ? payload : payload?.message || 'Registration failed.';
      })
      .addCase(fetchProfile.fulfilled, (state, action) => {
        state.user = action.payload;
        state.isAuthenticated = true;
        state.isInitialized = true;
      })
      .addCase(fetchProfile.rejected, (state) => {
        state.user = null;
        state.isAuthenticated = false;
        state.isInitialized = true;
        clearAuthStorage();
      })
      .addCase(restoreSession.fulfilled, (state, action) => {
        state.isInitialized = true;
        if (action.payload) {
          state.user = action.payload;
          state.isAuthenticated = true;
        } else {
          state.user = null;
          state.isAuthenticated = false;
        }
      })
      .addCase(restoreSession.rejected, (state) => {
        state.isInitialized = true;
        state.user = null;
        state.isAuthenticated = false;
        clearAuthStorage();
      });
  },
});

export const { logout, clearError, setAuthenticatedUser } = authSlice.actions;
export default authSlice.reducer;
