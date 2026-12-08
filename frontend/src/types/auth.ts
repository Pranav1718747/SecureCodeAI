export type UserRole =
  | 'USER'
  | 'DEVELOPER'
  | 'SECURITY_ANALYST'
  | 'SECURITY_LEAD'
  | 'AUDITOR'
  | 'ORG_ADMIN'
  | 'ADMIN';

export interface UserOrganization {
  id: string;
  name: string;
  slug: string;
}

export interface User {
  id: string;
  email: string;
  first_name: string;
  last_name: string;
  full_name?: string;
  role: UserRole;
  email_verified?: boolean;
  organization: UserOrganization | string | null;
  organization_name?: string | null;
}

export interface TokenResponse {
  access: string;
  refresh?: string;
  user?: User;
}

export interface LoginCredentials {
  email: string;
  password?: string;
  remember_me?: boolean;
  sso_token?: string;
}

export interface RegisterPayload {
  full_name: string;
  email: string;
  password: string;
  confirm_password: string;
}

export interface RegisterResponse {
  success: boolean;
  message: string;
  user: User;
  requires_verification: boolean;
  verification_email_sent: boolean;
  email_configured: boolean;
  access?: string;
  refresh?: string;
}

export interface PasswordResetRequestPayload {
  email: string;
}

export interface PasswordResetConfirmPayload {
  token: string;
  new_password: string;
  confirm_password: string;
}

export interface VerifyEmailPayload {
  token: string;
}

export interface ResendVerificationPayload {
  email: string;
}

export interface ApiActionResponse {
  success: boolean;
  message: string;
  email_configured?: boolean;
  email_sent?: boolean;
  user?: User;
}

export interface AuthState {
  user: User | null;
  isAuthenticated: boolean;
  isInitialized: boolean;
  isLoading: boolean;
  error: string | null;
}
