import { Download, ExternalLink, Info, MessagesSquare } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, errorMessage } from "../../services/api";
import type { SearchResult } from "../../types";
import { formatDate } from "../../utils/format";
import { Badge, Button, Card, Highlight } from "../layout/ui";

export function viewerUrl(id: number, opts: { page?: number | null; q?: string; chat?: boolean; terms?: string[] } = {}) {
  const p = new URLSearchParams();
  if (opts.page) p.set("page", String(opts.page));
  if (opts.q) p.set("q", opts.q);
  if (opts.terms?.length) p.set("hl", opts.terms.slice(0, 12).join("|"));
  if (opts.chat) p.set("chat", "1");
  const s = p.toString();
  return `/viewer/${id}${s ? `?${s}` : ""}`;
}

export function ResultCard({ r, query }: { r: SearchResult; query: string }) {
  const navigate = useNavigate();
  const [downloading, setDownloading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [showScores, setShowScores] = useState(false);
  const pct = Math.round(r.relevance_score * 100);

  async function download() {
    setDownloading(true);
    setErr(null);
    try { await api.download(r.document_id, r.document_name); } catch (e) { setErr(errorMessage(e)); }
    finally { setDownloading(false); }
  }

  return (
    <Card className="p-5">
      <div className="flex items-start gap-4">
        <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-indigo-50 text-xs font-bold uppercase text-indigo-700">
          {r.file_extension ?? "doc"}
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <button onClick={() => navigate(viewerUrl(r.document_id, { page: r.page_number, q: query, terms: r.highlight_terms }))}
              className="truncate text-left text-lg font-semibold text-slate-900 hover:text-indigo-700">
              {r.document_title || r.document_name}
            </button>
            <button onClick={() => setShowScores((s) => !s)} title="Score breakdown"
              className="rounded-full bg-emerald-50 px-2 py-0.5 text-xs font-semibold text-emerald-700">
              {pct}% match
            </button>
          </div>
          <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-1 text-xs text-slate-500">
            <span>{r.document_name}</span>
            {r.document_type && <span>· {r.document_type}</span>}
            {r.department && <span>· {r.department}</span>}
            {r.category && <span>· {r.category}</span>}
            <span>· Modified {formatDate(r.last_modified_date)}</span>
          </div>
          {r.document_description && <p className="mt-2 text-sm text-slate-600">{r.document_description}</p>}
          <blockquote className="mt-3 border-l-4 border-indigo-200 bg-slate-50 px-3 py-2 text-sm text-slate-700">
            <Highlight text={r.snippet} terms={r.highlight_terms} />
            <div className="mt-1 text-xs text-slate-500">
              {r.page_number ? `Page ${r.page_number}` : "Matched passage"}
              {r.section_heading && ` · ${r.section_heading}`}
              {r.matched_pages.length > 1 && ` · also pages ${r.matched_pages.filter((p) => p !== r.page_number).slice(0, 6).join(", ")}`}
            </div>
          </blockquote>
          <div className="mt-3 flex flex-wrap gap-1.5">
            {r.match_reasons.map((m) => <Badge key={m} tone="bg-indigo-50 text-indigo-700">{m}</Badge>)}
          </div>
          {showScores && (
            <div className="mt-3 grid grid-cols-4 gap-2 text-xs">
              {Object.entries(r.score_breakdown).map(([k, v]) => (
                <div key={k} className="rounded bg-slate-50 p-2">
                  <div className="capitalize text-slate-500">{k}</div>
                  <div className="font-semibold text-slate-800">{(v * 100).toFixed(0)}%</div>
                </div>
              ))}
            </div>
          )}
          {err && <p className="mt-2 text-sm text-rose-600">{err}</p>}
          <div className="mt-4 flex flex-wrap gap-2">
            <Button variant="primary" icon={<ExternalLink className="h-4 w-4" />}
              onClick={() => navigate(viewerUrl(r.document_id, { page: r.page_number, q: query, terms: r.highlight_terms }))}>Open</Button>
            <Button icon={<MessagesSquare className="h-4 w-4" />}
              onClick={() => navigate(viewerUrl(r.document_id, { page: r.page_number, chat: true }))}>Chat</Button>
            {r.source_document_id && <Button icon={<Download className="h-4 w-4" />} loading={downloading} onClick={() => void download()}>Download</Button>}
            <Button variant="ghost" icon={<Info className="h-4 w-4" />} onClick={() => navigate(`/documents/${r.document_id}`)}>
              View Details
            </Button>
          </div>
        </div>
      </div>
    </Card>
  );
}
