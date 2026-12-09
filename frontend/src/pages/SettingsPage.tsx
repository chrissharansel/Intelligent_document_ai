import { Activity, CircleCheck, RefreshCw, TriangleExclamationPoint } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Badge, Button, Card, ErrorBox, PageHeader, Spinner } from "../components/layout/ui";
import { useAuth } from "../context/AuthContext";
import { useAsync } from "../hooks/useAsync";
import { api, errorMessage } from "../services/api";

const CHECKS = [
  ["app-db", "MongoDB application store (one collection)"],
  ["source-db", "Source database (read-only)"], ["vector-db", "Universal Vector Store"],
  ["embedding-model", "Local embedding model"], ["gemini", "Google Gemini"],
] as const;

function HealthRow({ part, label }: { part: (typeof CHECKS)[number][0]; label: string }) {
  const [live, setLive] = useState(false);
  const { data, loading, reload } = useAsync(() => api.health(part, live), [live]);
  const status = String(data?.status ?? "");
  const ok = ["ok", "configured"].includes(status);
  return (
    <div className="flex items-start justify-between gap-3 py-3">
      <div className="flex items-start gap-3">
        {loading ? <Activity className="mt-0.5 h-5 w-5 animate-pulse text-slate-400" />
          : ok ? <CircleCheck className="mt-0.5 h-5 w-5 text-emerald-600" /> : <TriangleExclamationPoint className="mt-0.5 h-5 w-5 text-rose-600" />}
        <div>
          <div className="font-medium text-slate-800">{label}</div>
          <div className="text-xs text-slate-500">
            {data && Object.entries(data).filter(([k]) => k !== "status").map(([k, v]) => `${k}: ${String(v)}`).join(" · ")}
          </div>
        </div>
      </div>
      <div className="flex shrink-0 gap-1">
        <Badge tone={ok ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-800"}>{status || "…"}</Badge>
        {part === "gemini" && <Button variant="ghost" onClick={() => (live ? void reload() : setLive(true))}>Live test</Button>}
        <Button variant="ghost" icon={<RefreshCw className="h-3.5 w-3.5" />} onClick={() => void reload()} />
      </div>
    </div>
  );
}

export default function SettingsPage() {
  const { isAdmin, user } = useAuth();
  const settings = useAsync(api.settings, []);
  const users = useAsync(() => (isAdmin ? api.users() : Promise.resolve([])), [isAdmin]);
  const [weights, setWeights] = useState<Record<string, number>>({});
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [pw, setPw] = useState({ current: "", next: "" });

  useEffect(() => {
    if (settings.data) setWeights(settings.data.search_weights as Record<string, number>);
  }, [settings.data]);

  async function saveWeights(reset = false) {
    setBusy(true);
    setMsg(null);
    try {
      if (reset) await api.resetWeights(); else await api.setWeights(weights);
      await settings.reload(true);
      setMsg({ ok: true, text: reset ? "Weights reset to defaults" : "Search weights saved (normalised to 100%)" });
    } catch (e) { setMsg({ ok: false, text: errorMessage(e) }); } finally { setBusy(false); }
  }

  async function changePassword(e: FormEvent) {
    e.preventDefault();
    try { await api.changePassword(pw.current, pw.next); setPw({ current: "", next: "" }); setMsg({ ok: true, text: "Password changed" }); }
    catch (err) { setMsg({ ok: false, text: errorMessage(err) }); }
  }

  if (settings.loading && !settings.data) return <Spinner />;
  if (settings.error) return <ErrorBox message={settings.error} />;
  const s = settings.data ?? {};
  const total = Object.values(weights).reduce((a, b) => a + b, 0) || 1;

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader title="Settings" subtitle="System health, search tuning and your account" />
      {msg && <p className={`mb-4 text-sm ${msg.ok ? "text-emerald-700" : "text-rose-700"}`}>{msg.text}</p>}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card className="p-5 lg:col-span-2">
          <h2 className="mb-1 font-semibold">System health</h2>
          <div className="divide-y divide-slate-100">{CHECKS.map(([p, l]) => <HealthRow key={p} part={p} label={l} />)}</div>
        </Card>

        <Card className="p-5">
          <h2 className="mb-1 font-semibold">Hybrid search weights</h2>
          <p className="mb-4 text-xs text-slate-500">Tune with real queries using scripts/evaluate_search.py; weights are normalised to sum to 100%.</p>
          {Object.entries(weights).map(([k, v]) => (
            <div key={k} className="mb-3">
              <div className="mb-1 flex justify-between text-sm"><span className="capitalize">{k}</span><span>{Math.round((v / total) * 100)}%</span></div>
              <input type="range" min={0} max={1} step={0.05} value={v} disabled={!isAdmin}
                onChange={(e) => setWeights({ ...weights, [k]: Number(e.target.value) })} className="w-full accent-indigo-600" />
            </div>
          ))}
          {isAdmin && (
            <div className="flex gap-2">
              <Button variant="primary" loading={busy} onClick={() => void saveWeights()}>Save weights</Button>
              <Button onClick={() => void saveWeights(true)} disabled={busy}>Reset to defaults</Button>
            </div>
          )}
        </Card>

        <Card className="p-5">
          <h2 className="mb-3 font-semibold">Configuration</h2>
          <dl className="grid grid-cols-2 gap-y-1.5 text-sm">
            {[["LLM", `${s.llm_provider} · ${s.gemini_model}`], ["Gemini key", s.gemini_configured ? "configured on server" : "not configured"],
              ["Embeddings", `${s.embedding_model} (${s.embedding_dimension}d, ${s.embedding_device})`],
              ["UVS model identifier", String(s.uvs_embedding_model_name ?? "not configured")],
              ["Chunking", `${s.chunk_size} chars, ${s.chunk_overlap} overlap`], ["Hybrid search", s.hybrid_search_enabled ? "on" : "off"],
              ["Cross-encoder reranker", s.reranker_enabled ? "on" : "off"], ["Source", `${s.source_db_type} · ${s.source_mapping_profile}`],
              ["Application database", `MongoDB · ${s.application_store ?? "mongodb"}`], ["Formats", (s.supported_extensions as string[] | undefined)?.join(", ")]]
              .map(([k, v]) => <div key={String(k)} className="contents"><dt className="text-slate-500">{k}</dt><dd className="break-words">{String(v)}</dd></div>)}
          </dl>
        </Card>

        <Card className="p-5">
          <h2 className="mb-3 font-semibold">Change password ({user?.username})</h2>
          <form onSubmit={changePassword} className="space-y-2">
            <input type="password" required placeholder="Current password" value={pw.current}
              onChange={(e) => setPw({ ...pw, current: e.target.value })} className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm" />
            <input type="password" required minLength={8} placeholder="New password (8+ characters)" value={pw.next}
              onChange={(e) => setPw({ ...pw, next: e.target.value })} className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm" />
            <Button type="submit" variant="primary">Update password</Button>
          </form>
        </Card>

        {isAdmin && (
          <Card className="p-5">
            <h2 className="mb-1 font-semibold">Users</h2>
            <p className="mb-3 text-xs text-slate-500">Manage with scripts/manage_users.py (add, password, disable).</p>
            <ul className="divide-y divide-slate-100 text-sm">
              {(users.data ?? []).map((u) => (
                <li key={u.user_id} className="flex justify-between py-1.5">
                  <span>{u.username}{u.full_name ? ` · ${u.full_name}` : ""}</span>
                  <span className="text-xs text-slate-500">{u.role} · {u.departments || "all departments"} {u.active !== "Y" && "· disabled"}</span>
                </li>
              ))}
            </ul>
          </Card>
        )}
      </div>
    </div>
  );
}
