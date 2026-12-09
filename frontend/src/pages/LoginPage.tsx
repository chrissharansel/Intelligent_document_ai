import { Lock, Sparkles } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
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

  return (
    <div className="flex min-h-full items-center justify-center bg-gradient-to-br from-slate-900 to-indigo-900 p-6">
      <form onSubmit={submit} className="w-full max-w-sm rounded-2xl bg-white p-8 shadow-2xl">
        <div className="mb-6 flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-indigo-600">
            <Sparkles className="h-6 w-6 text-white" />
          </div>
          <div>
            <h1 className="text-lg font-semibold text-slate-900">Intelligent Document Copilot</h1>
            <p className="text-xs text-slate-500">Sign in to search and chat with your documents</p>
          </div>
        </div>
        <label className="mb-1 block text-sm font-medium text-slate-700">Username</label>
        <input value={username} onChange={(e) => setUsername(e.target.value)} autoFocus required
          className="mb-4 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        <label className="mb-1 block text-sm font-medium text-slate-700">Password</label>
        <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required
          className="mb-5 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        {error && <div className="mb-4"><ErrorBox message={error} /></div>}
        <Button type="submit" variant="primary" loading={busy} icon={<Lock className="h-4 w-4" />} className="w-full py-2">
          Sign in
        </Button>
      </form>
    </div>
  );
}
