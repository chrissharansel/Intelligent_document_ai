import { Activity, CircleCheck, Clock, Database, FileText, Layers, TriangleExclamationPoint } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Badge, Card, ErrorBox, PageHeader, Spinner } from "../components/layout/ui";
import { useAsync } from "../hooks/useAsync";
import { api } from "../services/api";
import { formatDate, formatNumber } from "../utils/format";

function Stat({ label, value, icon, tone }: { label: string; value: ReactNode; icon: ReactNode; tone: string }) {
  return (
    <Card className="p-5">
      <div className="flex items-center justify-between">
        <span className="text-sm text-slate-500">{label}</span>
        <span className={`rounded-lg p-2 ${tone}`}>{icon}</span>
      </div>
      <div className="mt-3 text-2xl font-semibold text-slate-900">{value}</div>
    </Card>
  );
}

function Section<T>({ state, children }: {
  state: { data: T | null; loading: boolean; error: string | null; reload: () => Promise<void> };
  children: (data: T) => ReactNode;
}) {
  if (state.loading && !state.data) return <div className="h-24 animate-pulse rounded bg-slate-100" />;
  if (state.error && !state.data) return <ErrorBox message={state.error} onRetry={() => void state.reload()} />;
  return state.data ? <>{children(state.data)}</> : null;
}

export default function DashboardPage() {
  // Four independent, cheap requests: each section appears as soon as its own data arrives,
  // and a slow part (e.g. the source-DB count) no longer blocks the whole page.
  const summary = useAsync(api.dashboardSummary, [], { pollMs: 15000 });
  const activity = useAsync(api.dashboardActivity, [], { pollMs: 60000 });
  const types = useAsync(api.dashboardTypes, [], { pollMs: 60000 });
  const recent = useAsync(api.dashboardRecent, [], { pollMs: 30000 });
  const data = summary.data;
  if (summary.loading && !data) return <Spinner />;
  if (summary.error && !data) return <ErrorBox message={summary.error} onRetry={() => void summary.reload()} />;
  if (!data) return null;

  return (
    <div>
      <PageHeader title="Dashboard" subtitle="Repository, indexing and search activity at a glance" />
      {data.source_error && <div className="mb-4"><ErrorBox message={`Source database: ${data.source_error}`} /></div>}
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-3 xl:grid-cols-6">
        <Stat label="Total documents" value={formatNumber(data.total_documents)}
          icon={<FileText className="h-4 w-4 text-indigo-700" />} tone="bg-indigo-50" />
        <Stat label="Indexed" value={formatNumber(data.indexed_documents)}
          icon={<CircleCheck className="h-4 w-4 text-emerald-700" />} tone="bg-emerald-50" />
        <Stat label="Pending" value={formatNumber(data.pending_documents)}
          icon={<Clock className="h-4 w-4 text-amber-700" />} tone="bg-amber-50" />
        <Stat label="Failed" value={formatNumber(data.failed_documents)}
          icon={<TriangleExclamationPoint className="h-4 w-4 text-rose-700" />} tone="bg-rose-50" />
        <Stat label="Chunks" value={formatNumber(data.total_chunks)}
          icon={<Layers className="h-4 w-4 text-sky-700" />} tone="bg-sky-50" />
        <Stat label="Embeddings" value={formatNumber(data.total_embeddings)}
          icon={<Database className="h-4 w-4 text-violet-700" />} tone="bg-violet-50" />
      </div>

      {data.current_job && (
        <Card className="mt-4 flex items-center gap-4 p-4">
          <Activity className="h-5 w-5 animate-pulse text-sky-600" />
          <div className="flex-1 text-sm">
            Ingestion job #{data.current_job.job_id} running — {data.current_job.processed_documents} /{" "}
            {data.current_job.total_documents} documents
            {data.current_job.current_document && <span className="text-slate-500"> · {data.current_job.current_document}</span>}
          </div>
          <Link to="/ingestion" className="text-sm font-medium text-indigo-600">Open monitor</Link>
        </Card>
      )}

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card className="p-5 lg:col-span-2">
          <Section state={activity}>{(a) => { const maxSearch = Math.max(1, ...a.search_activity.map((d) => d.searches)); return (<>
          <div className="mb-4 flex items-baseline justify-between">
            <h2 className="font-semibold text-slate-800">Search activity (14 days)</h2>
            <span className="text-sm text-slate-500">{formatNumber(a.total_searches)} searches in total</span>
          </div>
          <div className="flex h-40 items-end gap-1.5">
            {a.search_activity.map((d) => (
              <div key={d.date} className="group flex flex-1 flex-col items-center gap-1">
                <span className="text-[10px] text-slate-500 opacity-0 group-hover:opacity-100">{d.searches}</span>
                <div className="w-full rounded-t bg-indigo-500/80" style={{ height: `${(d.searches / maxSearch) * 120 + 2}px` }}
                  title={`${d.date}: ${d.searches}`} />
                <span className="text-[10px] text-slate-400">{d.date.slice(8)}</span>
              </div>
            ))}
          </div>
          </>); }}</Section>
        </Card>

        <Card className="p-5">
          <h2 className="mb-4 font-semibold text-slate-800">Ingestion status</h2>
          <div className="space-y-2">
            {Object.entries(data.ingestion_status).length === 0 && <p className="text-sm text-slate-500">Nothing ingested yet.</p>}
            {Object.entries(data.ingestion_status).map(([k, v]) => (
              <div key={k} className="flex items-center justify-between text-sm"><Badge>{k}</Badge><span>{formatNumber(v)}</span></div>
            ))}
          </div>
        </Card>

        <Card className="p-5">
          <h2 className="mb-4 font-semibold text-slate-800">Document types</h2>
          <Section state={types}>{(ty) => { const maxType = Math.max(1, ...ty.document_types.map((d) => d.count)); return (
          <div className="space-y-2.5">
            {ty.document_types.map((t) => (
              <div key={t.file_extension}>
                <div className="mb-1 flex justify-between text-xs text-slate-600">
                  <span className="uppercase">{t.file_extension}</span><span>{t.count}</span>
                </div>
                <div className="h-2 rounded bg-slate-100">
                  <div className="h-2 rounded bg-indigo-500" style={{ width: `${(t.count / maxType) * 100}%` }} />
                </div>
              </div>
            ))}
            {!ty.document_types.length && <p className="text-sm text-slate-500">No indexed documents yet.</p>}
          </div>
          ); }}</Section>
        </Card>

        <Card className="p-5 lg:col-span-2">
          <h2 className="mb-3 font-semibold text-slate-800">Recently accessed documents</h2>
          <Section state={recent}>{(rd) => (<>
          {!rd.recent_documents.length && <p className="text-sm text-slate-500">No documents opened yet.</p>}
          <ul className="divide-y divide-slate-100">
            {rd.recent_documents.map((d) => (
              <li key={d.document_id} className="flex items-center justify-between py-2 text-sm">
                <Link to={`/viewer/${d.document_id}`} className="font-medium text-indigo-700 hover:underline">
                  {d.document_title || d.document_name}
                </Link>
                <span className="text-xs text-slate-500">{formatDate(d.last_accessed, true)}</span>
              </li>
            ))}
          </ul>
          </>)}</Section>
        </Card>
      </div>
    </div>
  );
}
