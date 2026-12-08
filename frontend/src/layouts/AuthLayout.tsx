import { Outlet } from 'react-router-dom';

export const AuthLayout = () => {
  return (
    <div className="min-h-screen bg-[#09111F] relative overflow-x-hidden flex flex-col justify-center px-4 py-8 sm:py-12 sm:px-6 lg:px-8">
      <div
        aria-hidden="true"
        className="pointer-events-none fixed inset-0 bg-[radial-gradient(ellipse_at_top,_rgba(16,185,129,0.08),_transparent_55%)]"
      />

      <div className="relative z-10 sm:mx-auto sm:w-full sm:max-w-md text-center">
        <h1 className="text-2xl sm:text-3xl font-extrabold tracking-tight text-[#F8FAFC]">
          SecureCode AI
        </h1>
        <p className="mt-1.5 text-xs text-[#94A3B8] font-mono">
          Autonomous Security Engineering Platform
        </p>
      </div>

      <div className="relative z-10 mt-6 sm:mt-8 sm:mx-auto sm:w-full sm:max-w-md">
        <div className="bg-[#111827] py-7 px-5 shadow-[0_10px_30px_rgba(0,0,0,0.35)] rounded-[20px] sm:py-8 sm:px-9 border border-white/[0.06]">
          <Outlet />
        </div>
      </div>
    </div>
  );
};
