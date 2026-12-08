import { Outlet, Navigate } from 'react-router-dom';
import { useSelector } from 'react-redux';
import { Shield } from 'lucide-react';
import { RootState } from '../store';
import { Navbar } from '../components/Navbar';

export const MainLayout = () => {
  const { isAuthenticated, isInitialized } = useSelector((state: RootState) => state.auth);

  if (!isInitialized) {
    return (
      <div className="min-h-screen bg-[#09111F] flex flex-col items-center justify-center gap-3 text-[#94A3B8]">
        <Shield className="h-9 w-9 text-[#10B981] animate-pulse" />
        <p className="text-xs font-mono">Restoring SecureCode AI session...</p>
      </div>
    );
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }

  return (
    <div className="min-h-screen bg-slate-950 flex flex-col">
      <Navbar />
      <main className="flex-1 max-w-7xl w-full mx-auto p-4 sm:p-6 lg:p-8">
        <Outlet />
      </main>
    </div>
  );
};
