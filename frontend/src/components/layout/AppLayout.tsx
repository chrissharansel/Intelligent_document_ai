import {
  BookA, Database, FileText, LayoutDashboard, LogOut, MessagesSquare, Search, Settings,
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
  { to: "/terminology", label: "Terminology", icon: BookA },
];

/** Typographic wordmark (brand guide section 2). */
export function Wordmark({ onLight = false }: { onLight?: boolean }) {
  return (
    <span className={`wordmark ${onLight ? "on-light" : ""}`} aria-label="Doyensys — Value Innovation">
      <span className="wordmark-name"><span>DOYENSYS</span></span>
      <span className="wordmark-tag">Value Innovation</span>
    </span>
  );
}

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
  const ghostDark = "inline-flex items-center gap-1.5 rounded-full border border-white/35 px-3 py-1 text-xs font-semibold " +
    "text-white transition-colors duration-200 hover:bg-white/10";
  return (
    <div className="flex h-screen flex-col overflow-hidden bg-white">
      {/* Top bar: dark gradient, wordmark + context chip left, global actions right (sticky). */}
      <header className="brand-hero shrink-0">
        <div className="flex items-center gap-4 px-8 py-3">
          <Wordmark />
          <span className="h-7 w-px bg-white/20" aria-hidden />
          <span className="context-chip hidden sm:inline">Data and Cloud Services · Document Copilot</span>
          <div className="ml-auto flex items-center gap-3">
            <div className="hidden text-right leading-tight md:block">
              <div className="text-[13px] font-semibold text-white">{user?.full_name || user?.username}</div>
              <div className="text-[11px] text-on-dark-label">{user?.role === "ADMIN" ? "Administrator" : "User"}</div>
            </div>
            <NavLink to="/settings" className={ghostDark}><Settings className="h-3.5 w-3.5" /> Settings</NavLink>
            <button onClick={logout} className={ghostDark}><LogOut className="h-3.5 w-3.5" /> Sign out</button>
          </div>
        </div>
      </header>

      {/* Text tabs: active = ink + 3px red underline */}
      <nav className="shrink-0 border-b border-line bg-white px-6" aria-label="Main">
        <div className="flex gap-1 overflow-x-auto">
          {NAV.map(({ to, label, icon: Icon, end }) => (
            <NavLink key={to} to={to} end={end}
              className={({ isActive }) => `brand-tab flex shrink-0 items-center gap-2 px-3 py-3 text-[13.5px] font-bold transition-colors duration-200 ${
                isActive ? "active text-ink" : "text-muted hover:text-ink"}`}>
              <Icon className="h-4 w-4" /> {label}
            </NavLink>
          ))}
        </div>
      </nav>

      <main className={`flex-1 overflow-y-auto ${fullBleed ? "" : "bg-white px-8 py-8"}`}>
        <Outlet />
      </main>
    </div>
  );
}
