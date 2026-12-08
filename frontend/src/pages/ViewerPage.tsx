import { ChevronLeft, Columns2, GripVertical, PanelLeft, PanelRight } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ChatPanel } from "../components/chat/ChatPanel";
import { Badge, Button, ErrorBox, Spinner } from "../components/layout/ui";
import { DocumentViewer } from "../components/viewer/DocumentViewer";
import { useAsync } from "../hooks/useAsync";
import { api } from "../services/api";
import type { Citation, ViewerTarget } from "../types";

type Layout = "split" | "document" | "chat";

export default function ViewerPage() {
  const id = Number(useParams().id);
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { data: doc, loading, error } = useAsync(() => api.document(id), [id]);
  const [layout, setLayout] = useState<Layout>("split");
  const [leftPct, setLeftPct] = useState(58);
  const [target, setTarget] = useState<ViewerTarget | null>(null);
  const dragging = useRef(false);
  const container = useRef<HTMLDivElement>(null);
  const terms = useMemo(() => (params.get("hl") ? params.get("hl")!.split("|").filter(Boolean)
    : params.get("q") ? [params.get("q")!] : []), [params]);

  useEffect(() => {
    const page = params.get("page");
    const section = params.get("section");
    if (page || section) setTarget({ page: page ? Number(page) : null, section, highlight: section, nonce: Date.now() });
  }, [params]);

  const onMove = useCallback((e: MouseEvent) => {
    if (!dragging.current || !container.current) return;
    const rect = container.current.getBoundingClientRect();
    setLeftPct(Math.min(80, Math.max(25, ((e.clientX - rect.left) / rect.width) * 100)));
  }, []);

  useEffect(() => {
    const up = () => { dragging.current = false; document.body.style.cursor = ""; };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", up);
    return () => { window.removeEventListener("mousemove", onMove); window.removeEventListener("mouseup", up); };
  }, [onMove]);

  function onCitation(c: Citation) {
    if (c.document_id !== id) {
      navigate(`/viewer/${c.document_id}?page=${c.page_number ?? ""}`);
      return;
    }
    if (layout === "chat") setLayout("split");
    setTarget({ page: c.page_number ?? null, section: c.section_heading ?? null, highlight: c.snippet, nonce: Date.now() });
  }

  if (loading) return <Spinner />;
  if (error || !doc) return <div className="p-8"><ErrorBox message={error ?? "Document not found"} /></div>;
  const showDoc = layout !== "chat";
  const showChat = layout !== "document";

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-3 border-b border-slate-200 bg-white px-4 py-2.5">
        <Button variant="ghost" icon={<ChevronLeft className="h-4 w-4" />} onClick={() => navigate(-1)}>Back</Button>
        <div className="min-w-0 flex-1">
          <div className="truncate font-semibold text-slate-900">{doc.document_title || doc.document_name}</div>
          <div className="truncate text-xs text-slate-500">{doc.document_name} · {doc.department ?? "—"} · {doc.total_pages ?? "?"} pages</div>
        </div>
        {doc.ingestion_status !== "COMPLETED" && <Badge>{doc.ingestion_status}</Badge>}
        <div className="flex rounded-lg border border-slate-200 p-0.5">
          {([["document", PanelLeft, "Document only"], ["split", Columns2, "Split view"], ["chat", PanelRight, "Chat only"]] as const).map(([k, Icon, title]) => (
            <button key={k} title={title} onClick={() => setLayout(k)}
              className={`rounded-md p-1.5 ${layout === k ? "bg-indigo-600 text-white" : "text-slate-500 hover:bg-slate-100"}`}>
              <Icon className="h-4 w-4" />
            </button>
          ))}
        </div>
      </div>
      <div ref={container} className="flex min-h-0 flex-1">
        {showDoc && (
          <div style={{ width: showChat ? `${leftPct}%` : "100%" }} className="min-w-0">
            <DocumentViewer documentId={id} documentName={doc.document_name} target={target} terms={terms} />
          </div>
        )}
        {showDoc && showChat && (
          <div onMouseDown={() => { dragging.current = true; document.body.style.cursor = "col-resize"; }}
            className="flex w-2 cursor-col-resize items-center justify-center bg-slate-200 hover:bg-indigo-300" title="Drag to resize">
            <GripVertical className="h-4 w-4 text-slate-500" />
          </div>
        )}
        {showChat && (
          <div style={{ width: showDoc ? `${100 - leftPct}%` : "100%" }} className="min-w-0 border-l border-slate-200">
            {doc.ingestion_status === "COMPLETED"
              ? <ChatPanel documentIds={[id]} onCitation={onCitation} compact />
              : <div className="p-6 text-sm text-slate-500">Chat becomes available once the document is indexed.</div>}
          </div>
        )}
      </div>
    </div>
  );
}
