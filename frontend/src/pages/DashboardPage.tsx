import { Activity } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Badge, Card, ErrorBox, Kicker, SoWhat, Spinner } from "../components/layout/ui";
import { useAsync } from "../hooks/useAsync";
import { api } from "../services/api";
import { formatDate, formatNumber } from "../utils/format";

// Categorical order (brand guide section 7).
const SERIES = ["var(--red)", "var(--navy)", "var(--teal)", "var(--red-deep)", "var(--blue)", "var(--orange)", "var(--faint)"];

/** Insight title for the activity chart: compares the last 7 days with the 7 before. */
function activityTitle(days: { searches: number }[]): string {
  const sum = (xs: { searches: number }[]) => xs.reduce((t, d) => t + d.searches, 0);
  const recent = sum(days.slice(-7));
  const before = sum(days.slice(-14, -7));
  if (!recent && !before) return "No searches in the last two weeks";
  if (!before) return `${recent} searches this week`;
  const change = Math.round(((recent - before) / before) * 100);
  if (change === 0) return `${recent} searches this week, level with last week`;
  return `${recent} searches this week, ${change > 0 ? "up" : "down"} ${Math.abs(change)}% on last week`;
}

/** Dark stat tile in the hero strip: number + 12.5px label (brand guide section 6). */
function Stat({ label, value, note }: { label: string; value: ReactNode; note?: ReactNode }) {
  return (
    <div className="px-5 py-4">
      <div className="stat-number text-white">{value}</div>
      <div className="mt-1 text-[12.5px] text-on-dark">{label}</div>
      {note && <div className="mt-0.5 text-[11px] text-on-dark-label">{note}</div>}
    </div>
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

  const coverage = data.total_documents ? Math.floor((data.indexed_documents / data.total_documents) * 1000) / 10 : null;

  return (
    <div>
      {/* Hero: eyebrow -> one-line promise -> lead -> stat strip (numbers first). */}
      <section className="brand-hero on-dark -mx-8 -mt-8 mb-8 px-8 pb-8 pt-10">
        <div className="eyebrow mb-3">Repository at a glance</div>
        <h1 className="display-title max-w-[15ch] text-white">Ask your documents.</h1>
        <p className="mt-3 max-w-[56ch] text-[15px] text-on-dark">
          {formatNumber(data.indexed_documents)} documents are searchable and ready for grounded answers
          {coverage !== null && <> — {coverage}% of the source repository</>}.
        </p>
        <div className="stat-strip mt-7 grid-cols-1 sm:grid-cols-3 xl:grid-cols-6">
          <Stat label="Source documents" value={formatNumber(data.total_documents)} />
          <Stat label="Indexed" value={formatNumber(data.indexed_documents)}
            note={coverage !== null ? `${coverage}% coverage` : undefined} />
          <Stat label="Pending" value={formatNumber(data.pending_documents)} />
          <Stat label="Failed" value={formatNumber(data.failed_documents)} />
          <Stat label="Chunks" value={formatNumber(data.total_chunks)} />
          <Stat label="Embeddings" value={formatNumber(data.total_embeddings)} />
        </div>
      </section>

      {data.source_error && <div className="mb-4"><ErrorBox message={`Source database: ${data.source_error}`} /></div>}

      {data.failed_documents > 0 && !data.current_job && (
        <div className="mb-6">
          <SoWhat title={`${formatNumber(data.failed_documents)} documents failed to ingest`}>
            They are not searchable yet. Review the errors and retry them from the{" "}
            <Link to="/ingestion" className="font-semibold text-indigo-700 hover:underline">Ingestion Monitor</Link>.
          </SoWhat>
        </div>
      )}

      {data.current_job && (
        <Card className="mb-6 flex items-center gap-4 p-4">
          <Activity className="h-5 w-5 animate-pulse text-sky-600" />
          <div className="flex-1 text-sm">
            <Badge>RUNNING</Badge>{" "}
            Ingestion job #{data.current_job.job_id}: {formatNumber(data.current_job.processed_documents)} /{" "}
            {formatNumber(data.current_job.total_documents)} documents
            {data.current_job.current_document && <span className="text-muted"> · {data.current_job.current_document}</span>}
          </div>
          <Link to="/ingestion" className="text-sm font-bold text-indigo-700 hover:underline">Open monitor</Link>
        </Card>
      )}

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card className="p-5 lg:col-span-2">
          <Section state={activity}>{(a) => { const maxSearch = Math.max(1, ...a.search_activity.map((d) => d.searches)); return (<>
          <Kicker>Search activity · 14 days</Kicker>
          <div className="mb-4 flex items-baseline justify-between gap-3">
            <h2 className="text-base font-extrabold">{activityTitle(a.search_activity)}</h2>
            <span className="text-[12.5px] text-muted">{formatNumber(a.total_searches)} searches in total</span>
          </div>
          <div className="flex h-40 items-end gap-1.5 border-b border-grid">
            {a.search_activity.map((d, i) => (
              <div key={d.date} className="group flex flex-1 flex-col items-center gap-1">
                <span className="text-[11px] font-bold tabular-nums text-muted opacity-0 group-hover:opacity-100">{d.searches}</span>
                <div className={`w-full rounded-t ${i === a.search_activity.length - 1 ? "bg-brand-red" : "bg-[#C9CDD5]"}`}
                  style={{ height: `${(d.searches / maxSearch) * 120 + 2}px` }}
                  title={`${d.date}: ${d.searches} searches`} aria-label={`${d.date}: ${d.searches} searches`} />
                <span className="text-[11px] text-muted">{d.date.slice(8)}</span>
              </div>
            ))}
          </div>
          </>); }}</Section>
        </Card>

        <Card className="p-5">
          <Kicker>Ingestion status</Kicker>
          <div className="space-y-2">
            {Object.entries(data.ingestion_status).length === 0 && <p className="text-sm text-slate-500">Nothing ingested yet.</p>}
            {Object.entries(data.ingestion_status).map(([k, v]) => (
              <div key={k} className="flex items-center justify-between border-b border-line py-1.5 text-sm last:border-0"><Badge>{k}</Badge><span className="font-bold tabular-nums">{formatNumber(v)}</span></div>
            ))}
          </div>
        </Card>

        <Card className="p-5">
          <Kicker>Document types</Kicker>
          <Section state={types}>{(ty) => { const maxType = Math.max(1, ...ty.document_types.map((d) => d.count)); return (
          <div className="space-y-2.5">
            {ty.document_types.map((t, i) => (
              <div key={t.file_extension}>
                <div className="mb-1 flex justify-between text-xs">
                  <span className="font-bold uppercase tracking-[.07em] text-muted">{t.file_extension}</span>
                  <span className="font-bold tabular-nums text-ink">{formatNumber(t.count)}</span>
                </div>
                <div className="h-2 rounded bg-grid">
                  <div className="h-2 rounded" style={{ width: `${(t.count / maxType) * 100}%`, background: SERIES[i % SERIES.length] }} />
                </div>
              </div>
            ))}
            {!ty.document_types.length && <p className="text-sm text-slate-500">No indexed documents yet.</p>}
          </div>
          ); }}</Section>
        </Card>

        <Card className="p-5 lg:col-span-2">
          <Kicker>Recently accessed documents</Kicker>
          <Section state={recent}>{(rd) => (<>
          {!rd.recent_documents.length && <p className="text-sm text-slate-500">No documents opened yet.</p>}
          <ul className="divide-y divide-slate-100">
            {rd.recent_documents.map((d) => (
              <li key={d.document_id} className="flex items-center justify-between py-2 text-sm">
                <Link to={`/viewer/${d.document_id}`} className="font-semibold text-indigo-700 hover:underline">
                  {d.document_title || d.document_name}
                </Link>
                <span className="text-xs tabular-nums text-muted">{formatDate(d.last_accessed, true)}</span>
              </li>
            ))}
          </ul>
          </>)}</Section>
        </Card>
      </div>
    </div>
  );
}
