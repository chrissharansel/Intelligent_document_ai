import { Files, MessagesSquare, Plus, Search, X } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { ChatPanel } from "../components/chat/ChatPanel";
import { Button, Card } from "../components/layout/ui";
import { useAsync, useDebounced } from "../hooks/useAsync";
import { api } from "../services/api";
import type { Citation, DocumentSummary } from "../types";
import { formatDate } from "../utils/format";

export default function ChatPage() {
  const navigate = useNavigate();
  const [selected, setSelected] = useState<DocumentSummary[]>([]);
  const [filter, setFilter] = useState("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [panelKey, setPanelKey] = useState(0);
  const q = useDebounced(filter, 250);
  const docs = useAsync(() => api.documents({ search: q || undefined, status: "COMPLETED", limit: 50 }), [q]);
  const sessions = useAsync(api.chatSessions, []);

  function toggle(d: DocumentSummary) {
    setSessionId(null);
    setSelected((s) => s.some((x) => x.document_id === d.document_id)
      ? s.filter((x) => x.document_id !== d.document_id) : s.length >= 20 ? s : [...s, d]);
  }

  function openSession(sid: string, ids: number[]) {
    // Fetch exactly the session's documents (previously: the newest 200, which could miss older ones).
    const load = ids.length ? api.documentsByIds(ids) : Promise.resolve({ items: [] as DocumentSummary[], total: 0 });
    load.then((r) => {
      setSelected(r.items);
      setSessionId(sid);
      setPanelKey((k) => k + 1);
    });
  }

  function onCitation(c: Citation) {
    navigate(`/viewer/${c.document_id}?page=${c.page_number ?? ""}${c.section_heading ? `&section=${encodeURIComponent(c.section_heading)}` : ""}`);
  }

  return (
    <div className="flex h-[calc(100vh-4rem)] gap-6">
      <div className="flex w-80 shrink-0 flex-col gap-4">
        <Card className="flex min-h-0 flex-1 flex-col p-4">
          <div className="mb-3 flex items-center gap-2 font-semibold text-slate-800"><Files className="h-4 w-4" /> Documents</div>
          <div className="relative mb-2">
            <Search className="absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
            <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Find documents"
              className="w-full rounded-lg border border-slate-300 py-1.5 pl-7 pr-2 text-sm" />
          </div>
          {selected.length > 0 && (
            <div className="mb-2 flex flex-wrap gap-1">
              {selected.map((d) => (
                <span key={d.document_id} className="inline-flex items-center gap-1 rounded-full bg-indigo-100 px-2 py-0.5 text-xs text-indigo-800">
                  <span className="max-w-40 truncate">{d.document_title || d.document_name}</span>
                  <button onClick={() => toggle(d)}><X className="h-3 w-3" /></button>
                </span>
              ))}
            </div>
          )}
          <ul className="min-h-0 flex-1 space-y-0.5 overflow-y-auto">
            {(docs.data?.items ?? []).map((d) => {
              const on = selected.some((x) => x.document_id === d.document_id);
              return (
                <li key={d.document_id}>
                  <label className={`flex cursor-pointer items-start gap-2 rounded-lg px-2 py-1.5 text-sm ${on ? "bg-indigo-50" : "hover:bg-slate-50"}`}>
                    <input type="checkbox" checked={on} onChange={() => toggle(d)} className="mt-0.5" />
                    <span className="min-w-0">
                      <span className="block truncate font-medium text-slate-800">{d.document_title || d.document_name}</span>
                      <span className="block truncate text-xs text-slate-500">{d.file_extension?.toUpperCase()} · {d.department ?? "—"}</span>
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
          <p className="mt-2 text-xs text-slate-500">
            {selected.length === 0 ? "No selection: questions search every document you can access."
              : `${selected.length} selected (up to 20).`}
          </p>
        </Card>
        <Card className="max-h-64 overflow-y-auto p-4">
          <div className="mb-2 flex items-center justify-between">
            <span className="flex items-center gap-2 font-semibold text-slate-800"><MessagesSquare className="h-4 w-4" /> History</span>
            <Button variant="ghost" icon={<Plus className="h-4 w-4" />}
              onClick={() => { setSessionId(null); setPanelKey((k) => k + 1); }}>New</Button>
          </div>
          <ul className="space-y-1">
            {(sessions.data ?? []).map((s) => (
              <li key={s.session_id}>
                <button onClick={() => openSession(s.session_id, s.document_ids ?? (s.document_id ? [s.document_id] : []))}
                  className={`w-full rounded px-2 py-1 text-left text-sm ${s.session_id === sessionId ? "bg-indigo-50 text-indigo-800" : "hover:bg-slate-50"}`}>
                  <span className="block truncate">{s.session_title}</span>
                  <span className="text-xs text-slate-400">{formatDate(s.updated_date, true)}</span>
                </button>
              </li>
            ))}
            {!sessions.data?.length && <li className="text-xs text-slate-500">No conversations yet.</li>}
          </ul>
        </Card>
      </div>
      <Card className="min-w-0 flex-1 overflow-hidden">
        <ChatPanel key={panelKey} documentIds={selected.map((d) => d.document_id)} sessionId={sessionId}
          onCitation={onCitation} onSession={(sid) => { setSessionId(sid); void sessions.reload(true); }} />
      </Card>
    </div>
  );
}
