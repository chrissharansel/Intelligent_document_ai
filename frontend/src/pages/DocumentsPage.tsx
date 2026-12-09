import { ChevronLeft, ChevronRight, Download, ExternalLink, Info, MessagesSquare } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { viewerUrl } from "../components/search/ResultCard";
import { Badge, Button, Card, Empty, ErrorBox, PageHeader, Select, Spinner } from "../components/layout/ui";
import { useAsync, useDebounced } from "../hooks/useAsync";
import { api, errorMessage } from "../services/api";
import { formatBytes, formatDate } from "../utils/format";

const PAGE = 25;

export default function DocumentsPage() {
  const navigate = useNavigate();
  const [search, setSearch] = useState("");
  const [type, setType] = useState("");
  const [dept, setDept] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const q = useDebounced(search, 300);
  const facets = useAsync(api.facets, []);
  const { data, loading, error, reload } = useAsync(
    () => api.documents({ search: q || undefined, document_type: type || undefined, department: dept || undefined,
                          status: status || undefined, offset, limit: PAGE }),
    [q, type, dept, status, offset]);

  async function download(id: number, name: string) {
    setBusy(id);
    setErr(null);
    try { await api.download(id, name); } catch (e) { setErr(errorMessage(e)); } finally { setBusy(null); }
  }

  return (
    <div>
      <PageHeader title="Documents" subtitle="Every document known to the index, with its processing status" />
      <div className="mb-4 flex flex-wrap gap-2">
        <input value={search} onChange={(e) => { setSearch(e.target.value); setOffset(0); }}
          placeholder="Filter by name, title or description"
          className="w-72 rounded-lg border border-slate-300 px-3 py-1.5 text-sm" />
        <Select value={type} onChange={(v) => { setType(v); setOffset(0); }} placeholder="All types" options={facets.data?.document_type ?? []} />
        <Select value={dept} onChange={(v) => { setDept(v); setOffset(0); }} placeholder="All departments" options={facets.data?.department ?? []} />
        <Select value={status} onChange={(v) => { setStatus(v); setOffset(0); }} placeholder="Any status"
          options={["COMPLETED", "PROCESSING", "PENDING", "FAILED", "SKIPPED"]} />
      </div>
      {err && <div className="mb-3"><ErrorBox message={err} /></div>}
      {error && <ErrorBox message={error} onRetry={() => void reload()} />}
      {loading && !data && <Spinner />}
      {data && data.items.length === 0 && <Empty title="No documents found">Run ingestion from the Ingestion Monitor.</Empty>}
      {data && data.items.length > 0 && (
        <Card className="overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-4 py-3">Document</th><th className="px-4 py-3">Type</th><th className="px-4 py-3">Department</th>
                <th className="px-4 py-3">Size</th><th className="px-4 py-3">Modified</th><th className="px-4 py-3">Status</th>
                <th className="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.items.map((d) => (
                <tr key={d.document_id} className="hover:bg-slate-50">
                  <td className="max-w-md px-4 py-3">
                    <div className="truncate font-medium text-slate-900">{d.document_title || d.document_name}</div>
                    <div className="truncate text-xs text-slate-500">{d.document_name}</div>
                  </td>
                  <td className="px-4 py-3 uppercase text-slate-600">{d.file_extension}</td>
                  <td className="px-4 py-3 text-slate-600">{d.department ?? "—"}</td>
                  <td className="px-4 py-3 text-slate-600">{formatBytes(d.file_size)}</td>
                  <td className="px-4 py-3 text-slate-600">{formatDate(d.source_modified_date)}</td>
                  <td className="px-4 py-3"><Badge>{d.ingestion_status}</Badge></td>
                  <td className="px-4 py-3">
                    <div className="flex justify-end gap-1">
                      <Button variant="ghost" title="Open" disabled={d.ingestion_status !== "COMPLETED"}
                        onClick={() => navigate(viewerUrl(d.document_id))} icon={<ExternalLink className="h-4 w-4" />} />
                      <Button variant="ghost" title="Chat" disabled={d.ingestion_status !== "COMPLETED"}
                        onClick={() => navigate(viewerUrl(d.document_id, { chat: true }))} icon={<MessagesSquare className="h-4 w-4" />} />
                      {d.source_document_id && <Button variant="ghost" title="Download" loading={busy === d.document_id}
                        onClick={() => void download(d.document_id, d.document_name)} icon={<Download className="h-4 w-4" />} />}
                      <Button variant="ghost" title="Details" onClick={() => navigate(`/documents/${d.document_id}`)}
                        icon={<Info className="h-4 w-4" />} />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="flex items-center justify-between border-t border-slate-100 px-4 py-3 text-sm text-slate-500">
            <span>{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}</span>
            <div className="flex gap-2">
              <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} icon={<ChevronLeft className="h-4 w-4" />}>Previous</Button>
              <Button disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)} icon={<ChevronRight className="h-4 w-4" />}>Next</Button>
            </div>
          </div>
        </Card>
      )}
    </div>
  );
}
