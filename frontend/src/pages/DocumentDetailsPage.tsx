import { Download, ExternalLink, MessagesSquare, RefreshCw } from "lucide-react";
import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { viewerUrl } from "../components/search/ResultCard";
import { Badge, Button, Card, ErrorBox, PageHeader, Spinner } from "../components/layout/ui";
import { useAuth } from "../context/AuthContext";
import { useAsync } from "../hooks/useAsync";
import { api, errorMessage } from "../services/api";
import { formatBytes, formatDate } from "../utils/format";

export default function DocumentDetailsPage() {
  const id = Number(useParams().id);
  const navigate = useNavigate();
  const { isAdmin } = useAuth();
  const { data: d, loading, error, reload } = useAsync(() => api.document(id), [id]);
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  async function run(label: string, fn: () => Promise<unknown>) {
    setBusy(label);
    setMsg(null);
    try { await fn(); await reload(true); } catch (e) { setMsg(errorMessage(e)); } finally { setBusy(null); }
  }

  if (loading && !d) return <Spinner />;
  if (error || !d) return <ErrorBox message={error ?? "Not found"} onRetry={() => void reload()} />;
  const rows: [string, React.ReactNode][] = [
    ["File name", d.document_name], ["Type", d.document_type ?? "—"], ["Format", d.file_extension?.toUpperCase() ?? "—"],
    ["Department", d.department ?? "—"], ["Category", d.category ?? "—"], ["Version", d.version ?? "—"],
    ["Size", formatBytes(d.file_size)], ["Pages / slides / sheets", d.total_pages ?? "—"],
    ["Last modified (source)", formatDate(d.source_modified_date, true)], ["Last indexed", formatDate(d.last_ingested_date, true)],
    ["Revision", d.revision ?? "—"], ["Chunks", d.total_chunks],
    ["Embedding model", d.embedding_model ? `${d.embedding_model} (${d.embedding_dimension} dims)` : "—"],
    ["OCR used", d.ocr_used === "Y" ? "Yes" : "No"], ["Source document ID", d.source_document_id],
  ];
  const meta = Object.entries(d.metadata ?? {}).filter(([k]) => !["chunk_size", "chunk_overlap"].includes(k));

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader title={d.document_title || d.document_name} subtitle={d.document_description ?? undefined}
        actions={<>
          <Button variant="primary" icon={<ExternalLink className="h-4 w-4" />} disabled={d.ingestion_status !== "COMPLETED"}
            onClick={() => navigate(viewerUrl(d.document_id))}>Open</Button>
          <Button icon={<MessagesSquare className="h-4 w-4" />} disabled={d.ingestion_status !== "COMPLETED"}
            onClick={() => navigate(viewerUrl(d.document_id, { chat: true }))}>Chat</Button>
          {d.source_document_id && <Button icon={<Download className="h-4 w-4" />} loading={busy === "dl"}
            onClick={() => void run("dl", () => api.download(d.document_id, d.document_name))}>Download</Button>}
          {isAdmin && !d.uvs_only && <Button icon={<RefreshCw className="h-4 w-4" />} loading={busy === "re"}
            onClick={() => void run("re", () => api.retryDocument(d.document_id))}>Re-index</Button>}
        </>} />
      {msg && <div className="mb-4"><ErrorBox message={msg} /></div>}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="p-5 lg:col-span-2">
          <div className="mb-3 flex items-center gap-2"><h2 className="font-semibold">Details</h2><Badge>{d.ingestion_status}</Badge></div>
          {d.error_message && <div className="mb-3"><ErrorBox message={d.error_message} /></div>}
          <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm">
            {rows.map(([k, v]) => (<div key={k} className="contents"><dt className="text-slate-500">{k}</dt><dd className="text-slate-900">{v}</dd></div>))}
          </dl>
          {meta.length > 0 && (
            <>
              <h3 className="mb-2 mt-5 text-sm font-semibold text-slate-700">Source attributes</h3>
              <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm">
                {meta.map(([k, v]) => (<div key={k} className="contents"><dt className="text-slate-500">{k.replaceAll("_", " ")}</dt>
                  <dd className="break-words text-slate-900">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd></div>))}
              </dl>
            </>
          )}
        </Card>
        <div className="space-y-6">
          <Card className="p-5">
            <h2 className="mb-3 font-semibold">Sections</h2>
            {!d.sections.length && <p className="text-sm text-slate-500">No headings detected.</p>}
            <ul className="space-y-1 text-sm">
              {d.sections.slice(0, 30).map((s) => (
                <li key={s}><button className="text-left text-indigo-700 hover:underline"
                  onClick={() => navigate(`/viewer/${d.document_id}?section=${encodeURIComponent(s)}`)}>{s}</button></li>
              ))}
            </ul>
          </Card>
          <Card className="p-5">
            <h2 className="mb-3 font-semibold">Terminology found</h2>
            {!d.terms.length && <p className="text-sm text-slate-500">No abbreviations defined in this document.</p>}
            <ul className="space-y-1.5 text-sm">
              {d.terms.map((t) => (
                <li key={t.term_id} className="flex items-center justify-between gap-2">
                  <span><strong>{t.original_term}</strong> = {t.expanded_term}</span><Badge>{t.status}</Badge>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      </div>
    </div>
  );
}
