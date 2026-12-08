import {
  BookA, Database, FileText, LayoutDashboard, LogOut, MessagesSquare, Search, Settings, Sparkles,
} from "lucide-react";
import { NavLink, Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { Spinner } from "./ui";

const NAV = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/search", label: "Intelligent Search", icon: Search },
  { to: "/documents", label: "Documents", icon: FileText },
  { to: "/chat", label: "Document Chat", icon: MessagesSquare },
  { to: "/ingestion", label: "Ingestion Monitor", icon: Database },
  { to: "/terminology", label: "Terminology Manager", icon: BookA },
  { to: "/settings", label: "Settings", icon: Settings },
];

export function RequireAuth() {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) return <Spinner label="Checking session…" />;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <AppLayout />;
}

function AppLayout() {
  const { user, logout } = useAuth();
  const location = useLocation();
  const fullBleed = location.pathname.startsWith("/viewer");
  return (
    <div className="flex h-screen overflow-hidden bg-slate-50">
      <aside className="flex w-60 shrink-0 flex-col border-r border-slate-200 bg-slate-900 text-slate-200">
        <div className="flex items-center gap-2 px-5 py-5">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-500">
            <Sparkles className="h-5 w-5 text-white" />
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold text-white">Document Copilot</div>
            <div className="text-xs text-slate-400">Search · RAG · Gemini</div>
          </div>
        </div>
        <nav className="flex-1 space-y-0.5 px-3">
          {NAV.map(({ to, label, icon: Icon, end }) => (
            <NavLink key={to} to={to} end={end}
              className={({ isActive }) => `flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition-colors ${
                isActive ? "bg-indigo-600 text-white" : "text-slate-300 hover:bg-slate-800 hover:text-white"}`}>
              <Icon className="h-4 w-4" /> {label}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-slate-800 p-4">
          <div className="text-sm font-medium text-white">{user?.full_name || user?.username}</div>
          <div className="text-xs text-slate-400">{user?.role === "ADMIN" ? "Administrator" : "User"}</div>
          <button onClick={logout} className="mt-3 flex items-center gap-2 text-xs text-slate-400 hover:text-white">
            <LogOut className="h-3.5 w-3.5" /> Sign out
          </button>
        </div>
      </aside>
      <main className={`flex-1 overflow-y-auto ${fullBleed ? "" : "p-8"}`}>
        <Outlet />
      </main>
    </div>
  );
}
