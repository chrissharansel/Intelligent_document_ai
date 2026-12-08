import { Lock } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { Wordmark } from "../components/layout/AppLayout";
import { Button, ErrorBox } from "../components/layout/ui";
import { useAuth } from "../context/AuthContext";
import { errorMessage } from "../services/api";

export default function LoginPage() {
  const { user, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const from = (location.state as { from?: string } | null)?.from ?? "/";

  if (user) return <Navigate to={from} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
      navigate(from, { replace: true });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const input = "mb-4 w-full rounded-lg border border-line bg-paper-soft px-3 py-2 text-sm text-ink focus:bg-white";
  return (
    <div className="brand-hero on-dark flex min-h-full flex-col">
      <header className="flex items-center gap-4 px-8 py-4">
        <Wordmark />
        <span className="h-7 w-px bg-white/20" aria-hidden />
        <span className="context-chip">Data and Cloud Services · Document Copilot</span>
      </header>
      <div className="grid flex-1 items-center gap-10 px-8 pb-16 lg:grid-cols-[1.35fr_.65fr] lg:px-16">
        <div className="max-w-xl">
          <div className="eyebrow mb-3">Intelligent Document Copilot</div>
          <h1 className="display-title text-white">Find it. Read it. Ask it.</h1>
          <p className="mt-4 max-w-[56ch] text-[15px] text-on-dark">
            Search the reusable repository in plain language, open the exact page, and get answers grounded in
            your documents, with citations.
          </p>
        </div>
        <form onSubmit={submit} className="w-full max-w-sm rounded-[14px] border border-line bg-white p-7 text-ink">
          <div className="kicker mb-4">Sign in</div>
          <label htmlFor="login-user" className="mb-1 block text-[11px] font-bold uppercase tracking-[.07em] text-muted">Username</label>
          <input id="login-user" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus required
            autoComplete="username" className={input} />
          <label htmlFor="login-pass" className="mb-1 block text-[11px] font-bold uppercase tracking-[.07em] text-muted">Password</label>
          <input id="login-pass" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required
            autoComplete="current-password" className={`${input} mb-5`} />
          {error && <div className="mb-4"><ErrorBox message={error} /></div>}
          <Button type="submit" variant="primary" loading={busy} icon={<Lock className="h-4 w-4" />} className="w-full py-2.5">
            Sign in
          </Button>
        </form>
      </div>
    </div>
  );
}
