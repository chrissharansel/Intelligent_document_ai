import { Lock, Play, RefreshCw, Square } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, ErrorBox, PageHeader, Select, Spinner } from "../components/layout/ui";
import { useAuth } from "../context/AuthContext";
import { useAsync } from "../hooks/useAsync";
import { api, errorMessage } from "../services/api";
import { formatDate, formatNumber } from "../utils/format";

function Metric({ label, value }: { label: string; value: number | null | undefined }) {
  return (
    <Card className="p-4">
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-xl font-semibold text-slate-900">{formatNumber(value)}</div>
    </Card>
  );
}

export default function IngestionPage() {
  const { isAdmin } = useAuth();
  const status = useAsync(api.ingestionStatus, [], { pollMs: 3000 });
  const [logFilter, setLogFilter] = useState("");
  const logs = useAsync(() => api.ingestionLogs({ status: logFilter || undefined, limit: 200 }), [logFilter], { pollMs: 5000 });
  const facets = useAsync(api.facets, []);
  const [mode, setMode] = useState<"incremental" | "full">("incremental");
  const [dept, setDept] = useState("");
  const [cat, setCat] = useState("");
  const [type, setType] = useState("");
  const [sourceId, setSourceId] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [srcOffset, setSrcOffset] = useState(0);
  const source = useAsync(() => (isAdmin ? api.sourceDocuments({ offset: srcOffset, limit: 15 }) : Promise.resolve(null)),
    [srcOffset, isAdmin]);

  async function act(label: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(label);
    setMsg(null);
    try {
      await fn();
      setMsg({ ok: true, text: ok });
      await Promise.all([status.reload(true), logs.reload(true), source.reload(true)]);
    } catch (e) {
      setMsg({ ok: false, text: errorMessage(e) });
    } finally {
      setBusy(null);
    }
  }

  const s = status.data;
  if (status.loading && !s) return <Spinner />;
  if (status.error && !s) return <ErrorBox message={status.error} onRetry={() => void status.reload()} />;
  if (!s) return null;
  const job = s.current_job;

  return (
    <div>
      <PageHeader title="Ingestion Monitor"
        subtitle="Source documents are read from the read-only source database and indexed into the vector database" />
      {s.source_error && <div className="mb-4"><ErrorBox message={`Source database: ${s.source_error}`} /></div>}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-8">
        <Metric label="Source documents" value={s.source_documents} />
        <Metric label="Indexed" value={s.indexed_documents} />
        <Metric label="Pending" value={s.pending_documents} />
        <Metric label="Processing" value={s.processing_documents} />
        <Metric label="Failed" value={s.failed_documents} />
        <Metric label="Skipped" value={s.skipped_documents} />
        <Metric label="Chunks" value={s.total_chunks} />
        <Metric label="Embeddings" value={s.total_embeddings} />
      </div>

      <Card className="mt-4 p-5">
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="font-semibold">Processing</h2>
          {job ? <Badge>{job.status}</Badge> : <Badge tone="bg-slate-100 text-slate-600">Idle</Badge>}
          {job && <span className="text-sm text-slate-500">Job #{job.job_id} · {job.job_type} · started {formatDate(job.started_at, true)} by {job.started_by}</span>}
        </div>
        {job && (
          <div className="mt-3">
            <div className="h-3 overflow-hidden rounded-full bg-slate-100">
              <div className="h-3 rounded-full bg-indigo-500 transition-all" style={{ width: `${s.progress_percent ?? 0}%` }} />
            </div>
            <div className="mt-2 flex flex-wrap justify-between gap-2 text-sm text-slate-600">
              <span>{job.processed_documents} / {job.total_documents} ({s.progress_percent ?? 0}%) · ✓ {job.succeeded} · skipped {job.skipped} · failed {job.failed}</span>
              {job.current_document && <span className="truncate">Now: <strong>{job.current_document}</strong></span>}
            </div>
          </div>
        )}

        {isAdmin ? (
          <div className="mt-5 space-y-3 border-t border-slate-100 pt-4">
            <div className="flex flex-wrap items-center gap-2">
              <Select value={mode} onChange={(v) => setMode((v || "incremental") as "incremental" | "full")} placeholder="Mode"
                options={["incremental", "full"]} />
              <Select value={type} onChange={setType} placeholder="All document types" options={facets.data?.document_type ?? []} />
              <Select value={dept} onChange={setDept} placeholder="All departments" options={facets.data?.department ?? []} />
              <Select value={cat} onChange={setCat} placeholder="All categories" options={facets.data?.category ?? []} />
              <Button variant="primary" icon={<Play className="h-4 w-4" />} loading={busy === "start"} disabled={s.busy}
                onClick={() => void act("start", () => api.startIngestion({ mode, document_type: type || undefined,
                  department: dept || undefined, category: cat || undefined }), "Ingestion job started")}>
                Start ingestion
              </Button>
              <Button icon={<RefreshCw className="h-4 w-4" />} loading={busy === "retry"} disabled={s.busy || !s.failed_documents}
                onClick={() => void act("retry", () => api.startIngestion({ retry_failed: true }), "Retrying failed documents")}>
                Retry all failed
              </Button>
              <Button variant="danger" icon={<Square className="h-4 w-4" />} loading={busy === "cancel"} disabled={!s.busy}
                onClick={() => void act("cancel", () => api.cancelIngestion(), "Cancellation requested")}>Stop</Button>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <input value={sourceId} onChange={(e) => setSourceId(e.target.value)} placeholder="Source document ID"
                className="w-56 rounded-lg border border-slate-300 px-3 py-1.5 text-sm" />
              <Button icon={<Play className="h-4 w-4" />} loading={busy === "one"} disabled={!sourceId.trim()}
                onClick={() => void act("one", () => api.ingestSource(sourceId.trim()), `Document ${sourceId} processed`)}>
                Ingest single document
              </Button>
              <span className="text-xs text-slate-500">Incremental mode skips documents whose source modification date is unchanged; full mode re-checks content hashes.</span>
            </div>
          </div>
        ) : (
          <p className="mt-4 flex items-center gap-2 text-sm text-slate-500"><Lock className="h-4 w-4" /> Only administrators can start ingestion.</p>
        )}
        {msg && <p className={`mt-3 text-sm ${msg.ok ? "text-emerald-700" : "text-rose-700"}`}>{msg.text}</p>}
      </Card>

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card className="p-5">
          <h2 className="mb-3 font-semibold">Failed documents</h2>
          {!s.failed.length && <p className="text-sm text-slate-500">No failures.</p>}
          <ul className="divide-y divide-slate-100">
            {s.failed.map((f) => (
              <li key={f.document_id} className="py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="truncate text-sm font-medium">{f.document_name}</div>
                    <div className="text-xs text-slate-500">Source {f.source_document_id} · retries {f.retry_count ?? 0} · {formatDate(f.updated_date, true)}</div>
                  </div>
                  {isAdmin && (
                    <Button icon={<RefreshCw className="h-4 w-4" />} loading={busy === `r${f.document_id}`}
                      onClick={() => void act(`r${f.document_id}`, () => api.retryDocument(f.document_id), `Retried ${f.document_name}`)}>Retry</Button>
                  )}
                </div>
                {f.error_message && <p className="mt-1 break-words text-xs text-rose-700">{f.error_message}</p>}
              </li>
            ))}
          </ul>
        </Card>

        <Card className="p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="font-semibold">Processing log</h2>
            <Select value={logFilter} onChange={setLogFilter} placeholder="All statuses" options={["COMPLETED", "FAILED", "SKIPPED", "PROCESSING"]} />
          </div>
          <div className="max-h-96 overflow-y-auto">
            <table className="w-full text-xs">
              <thead className="sticky top-0 bg-white text-left text-slate-500">
                <tr><th className="py-1">Time</th><th>Source ID</th><th>Stage</th><th>Status</th><th>Detail</th></tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(logs.data ?? []).map((l) => (
                  <tr key={l.log_id}>
                    <td className="whitespace-nowrap py-1 pr-2">{formatDate(l.started_at, true)}</td>
                    <td className="pr-2">{l.source_document_id}</td>
                    <td className="pr-2">{l.processing_stage}</td>
                    <td className="pr-2"><Badge>{l.status}</Badge></td>
                    <td className="max-w-xs truncate text-slate-500" title={l.error_message ?? ""}>{l.error_message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      </div>

      {isAdmin && source.data && (
        <Card className="mt-4 p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="font-semibold">Source repository ({formatNumber(source.data.total)} documents, read-only)</h2>
            <div className="flex gap-2">
              <Button disabled={srcOffset === 0} onClick={() => setSrcOffset(Math.max(0, srcOffset - 15))}>Previous</Button>
              <Button disabled={srcOffset + 15 >= source.data.total} onClick={() => setSrcOffset(srcOffset + 15)}>Next</Button>
            </div>
          </div>
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr><th className="py-1">Source ID</th><th>Name</th><th>Type</th><th>Department</th><th>Modified</th><th>Status</th><th /></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {source.data.items.map((d) => (
                <tr key={d.source_document_id}>
                  <td className="py-1.5">{d.source_document_id}</td>
                  <td className="max-w-xs truncate">{d.document_title || d.document_name}</td>
                  <td>{d.document_type ?? "—"}</td><td>{d.department ?? "—"}</td>
                  <td>{formatDate(d.last_modified_date)}</td><td><Badge>{d.status}</Badge></td>
                  <td className="text-right">
                    <Button variant="ghost" loading={busy === `s${d.source_document_id}`}
                      onClick={() => void act(`s${d.source_document_id}`, () => api.ingestSource(d.source_document_id), `Processed ${d.document_name}`)}>
                      Ingest
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}

      {s.recent_jobs.length > 0 && (
        <Card className="mt-4 p-5">
          <h2 className="mb-3 font-semibold">Recent jobs</h2>
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr><th className="py-1">Job</th><th>Type</th><th>Status</th><th>Processed</th><th>OK</th><th>Skipped</th><th>Failed</th><th>Started</th><th>Finished</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {s.recent_jobs.map((j) => (
                <tr key={j.job_id}>
                  <td className="py-1.5">#{j.job_id}</td><td>{j.job_type}</td><td><Badge>{j.status}</Badge></td>
                  <td>{j.processed_documents}/{j.total_documents}</td><td>{j.succeeded}</td><td>{j.skipped}</td><td>{j.failed}</td>
                  <td>{formatDate(j.started_at, true)}</td><td>{formatDate(j.completed_at, true)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  );
}
