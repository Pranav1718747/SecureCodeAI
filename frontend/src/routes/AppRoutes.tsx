import { ReactNode } from 'react';
import { Routes, Route, Navigate } from 'react-router-dom';
import { useSelector } from 'react-redux';
import { RootState } from '../store';
import { AuthLayout } from '../layouts/AuthLayout';
import { MainLayout } from '../layouts/MainLayout';

// Pages
import { LoginPage } from '../pages/Login';
import { RegisterPage } from '../pages/Register';
import { ForgotPasswordPage } from '../pages/ForgotPassword';
import { ResetPasswordPage } from '../pages/ResetPassword';
import { VerifyEmailPage } from '../pages/VerifyEmail';
import { DashboardPage } from '../pages/Dashboard';
import { RepositoryPage } from '../pages/Repository';
import { ReviewPage } from '../pages/Review';
import { TrainingPage } from '../pages/Training';
import { SettingsPage } from '../pages/Settings';

const GuestOnlyRoute = ({ children }: { children: ReactNode }) => {
  const { isAuthenticated, isInitialized } = useSelector((state: RootState) => state.auth);

  if (isInitialized && isAuthenticated) {
    return <Navigate to="/dashboard" replace />;
  }
  return <>{children}</>;
};

export const AppRoutes = () => {
  return (
    <Routes>
      {/* Public Auth Routes */}
      <Route element={<AuthLayout />}>
        <Route
          path="/login"
          element={
            <GuestOnlyRoute>
              <LoginPage />
            </GuestOnlyRoute>
          }
        />
        <Route
          path="/register"
          element={
            <GuestOnlyRoute>
              <RegisterPage />
            </GuestOnlyRoute>
          }
        />
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/reset-password" element={<ResetPasswordPage />} />
        <Route path="/verify-email" element={<VerifyEmailPage />} />
      </Route>

      {/* Protected Routes */}
      <Route element={<MainLayout />}>
        <Route path="/" element={<Navigate to="/dashboard" replace />} />
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/repository/:id" element={<RepositoryPage />} />
        <Route path="/review/:scanId" element={<ReviewPage />} />
        <Route path="/training" element={<TrainingPage />} />
        <Route path="/settings" element={<SettingsPage />} />
      </Route>

      {/* Fallback */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
};
