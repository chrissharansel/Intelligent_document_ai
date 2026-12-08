import { Download, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { useAsync } from "../../hooks/useAsync";
import { api, apiUrl, errorMessage, tokenStore } from "../../services/api";
import type { Preview, ViewerTarget } from "../../types";
import { Button, ErrorBox, Spinner } from "../layout/ui";
import { ExtractedPreview, HtmlPreview, SheetsPreview, SlidesPreview, TextPreview } from "./OfficeViewers";
import { PdfViewer } from "./PdfViewer";

export function DocumentViewer({ documentId, documentName, target, terms }: {
  documentId: number; documentName: string; target: ViewerTarget | null; terms: string[];
}) {
  const { data: preview, loading, error, reload } = useAsync<Preview>(() => api.preview(documentId), [documentId]);
  const [pdfData, setPdfData] = useState<ArrayBuffer | null>(null);
  const [pdfError, setPdfError] = useState<string | null>(null);
  // "range": PDF.js streams the file with Range requests; "bytes": whole-file fallback.
  const [pdfMode, setPdfMode] = useState<"range" | "bytes">("range");
  const [find, setFind] = useState("");
  const [dlError, setDlError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setPdfData(null);
    setPdfError(null);
    if (preview?.kind === "pdf" && pdfMode === "bytes") {
      api.fileBytes(preview.content_url)
        .then((d) => { if (!cancelled) setPdfData(d); })
        .catch((e) => { if (!cancelled) setPdfError(errorMessage(e)); });
    }
    return () => { cancelled = true; };
  }, [preview, pdfMode]);

  useEffect(() => { setPdfMode("range"); }, [documentId]);

  const download = () => api.download(documentId, documentName).catch((e) => setDlError(errorMessage(e)));

  if (loading) return <Spinner label="Opening original document…" />;
  if (error || !preview) return <div className="p-6"><ErrorBox message={error ?? "Preview unavailable"} onRetry={() => void reload()} /></div>;

  if (preview.kind === "pdf") {
    if (pdfError) return <div className="p-6"><ErrorBox message={pdfError} /></div>;
    if (pdfMode === "range") {
      const token = tokenStore.get();
      return <PdfViewer url={apiUrl(preview.content_url)} authHeader={token ? `Bearer ${token}` : null}
        target={target} terms={terms} onDownload={() => void download()}
        onLoadError={() => setPdfMode("bytes")} />;
    }
    if (!pdfData) return <Spinner label="Loading PDF…" />;
    return <PdfViewer data={pdfData} target={target} terms={terms} onDownload={() => void download()} />;
  }

  const allTerms = find ? [find, ...terms] : terms;
  return (
    <div className="flex h-full flex-col bg-slate-100">
      <div className="flex items-center gap-2 border-b border-slate-200 bg-white px-3 py-2">
        <div className="relative">
          <Search className="absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
          <input value={find} onChange={(e) => setFind(e.target.value)} placeholder="Highlight in document"
            className="w-52 rounded border border-slate-300 py-1 pl-7 pr-2 text-sm" />
        </div>
        <span className="text-xs uppercase text-slate-400">{preview.kind === "extracted" ? "text preview" : preview.kind} preview</span>
        <Button className="ml-auto" variant="ghost" icon={<Download className="h-4 w-4" />} onClick={() => void download()}>
          Download original
        </Button>
      </div>
      {dlError && <div className="p-2"><ErrorBox message={dlError} /></div>}
      <div className="min-h-0 flex-1 overflow-auto p-6">
        {preview.kind === "html" && <HtmlPreview html={preview.html} target={target} terms={allTerms} />}
        {preview.kind === "slides" && <SlidesPreview slides={preview.slides} target={target} terms={allTerms} />}
        {preview.kind === "sheets" && <SheetsPreview sheets={preview.sheets} target={target} terms={allTerms} />}
        {preview.kind === "text" && <TextPreview text={preview.text} target={target} terms={allTerms} />}
        {preview.kind === "extracted" && <ExtractedPreview preview={preview} target={target} terms={allTerms} />}
      </div>
    </div>
  );
}
