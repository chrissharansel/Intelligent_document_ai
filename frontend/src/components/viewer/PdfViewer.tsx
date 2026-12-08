import {
  ChevronLeft, ChevronRight, Download, LayoutDashboard, Maximize2, Minimize2, Search, ZoomIn, ZoomOut,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import "react-pdf/dist/Page/AnnotationLayer.css";
import "react-pdf/dist/Page/TextLayer.css";
import type { ViewerTarget } from "../../types";
import { escapeRegExp } from "../../utils/format";
import { Button } from "../layout/ui";

pdfjs.GlobalWorkerOptions.workerSrc = new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url).toString();

type PdfProxy = { numPages: number; getPage: (n: number) => Promise<{ getTextContent: () => Promise<{ items: { str?: string }[] }> }> };

const norm = (s: string) => s.replace(/\s+/g, " ").trim().toLowerCase();

/** Thumbnail rendered only once it scrolls into view (a 300-page PDF no longer renders 300 canvases up front). */
function LazyThumb({ n, active, highlighted, onSelect }: {
  n: number; active: boolean; highlighted: boolean; onSelect: (n: number) => void;
}) {
  const ref = useRef<HTMLButtonElement>(null);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || visible) return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) { setVisible(true); io.disconnect(); }
    }, { rootMargin: "300px" });
    io.observe(el);
    return () => io.disconnect();
  }, [visible]);
  useEffect(() => { if (active) ref.current?.scrollIntoView({ block: "nearest" }); }, [active]);
  return (
    <button ref={ref} onClick={() => onSelect(n)}
      className={`mb-2 block w-full rounded border-2 p-0.5 ${active ? "border-indigo-500" : "border-transparent hover:border-slate-300"}`}>
      {visible
        ? <Page pageNumber={n} width={100} renderTextLayer={false} renderAnnotationLayer={false} />
        : <div className="h-[130px] w-[100px] bg-slate-100" />}
      <span className={`text-xs ${highlighted ? "font-bold text-amber-600" : "text-slate-500"}`}>{n}</span>
    </button>
  );
}

/**
 * `url` (preferred): PDF.js loads the file progressively with HTTP Range requests, so the
 * first page shows after a few hundred KB instead of after the whole BLOB has downloaded.
 * `data`: an already-downloaded file (fallback when range loading is not possible).
 */
export function PdfViewer({ data, url, authHeader, target, terms, onDownload, onLoadError }: {
  data?: ArrayBuffer | null; url?: string; authHeader?: string | null; target: ViewerTarget | null; terms: string[];
  onDownload: () => void; onLoadError?: (e: Error) => void;
}) {
  const file = useMemo(() => {
    if (data) return { data: new Uint8Array(data.slice(0)) };
    return { url: url ?? "", httpHeaders: authHeader ? { Authorization: authHeader } : undefined, withCredentials: false };
  }, [data, url, authHeader]);
  const options = useMemo(() => ({ rangeChunkSize: 256 * 1024, disableAutoFetch: true }), []);
  const [pdf, setPdf] = useState<PdfProxy | null>(null);
  const [numPages, setNumPages] = useState(0);
  const [page, setPage] = useState(1);
  const [scale, setScale] = useState(1.15);
  const [thumbs, setThumbs] = useState(true);
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState<number[]>([]);
  const [searching, setSearching] = useState(false);
  const [passage, setPassage] = useState<string | null>(null);
  const [full, setFull] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  // citation / search-result navigation
  useEffect(() => {
    if (!target) return;
    if (target.page && target.page >= 1) setPage(target.page);
    setPassage(target.highlight ? norm(target.highlight) : null);
  }, [target]);

  useEffect(() => {
    const onFs = () => setFull(document.fullscreenElement === box.current);
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  const runSearch = useCallback(async (q: string) => {
    if (!pdf || !q.trim()) { setMatches([]); return; }
    setSearching(true);
    const needle = q.trim().toLowerCase();
    const found: number[] = [];
    for (let i = 1; i <= pdf.numPages; i += 1) {
      const content = await (await pdf.getPage(i)).getTextContent();
      const text = content.items.map((it) => it.str ?? "").join(" ").toLowerCase();
      if (text.includes(needle)) found.push(i);
    }
    setMatches(found);
    setSearching(false);
    if (found.length) setPage(found.find((p) => p >= page) ?? found[0]);
  }, [pdf, page]);

  const highlightTerms = useMemo(() => [query, ...terms].map((t) => t.trim()).filter((t) => t.length > 1), [query, terms]);
  const regex = useMemo(() => highlightTerms.length
    ? new RegExp(`(${highlightTerms.sort((a, b) => b.length - a.length).map(escapeRegExp).join("|")})`, "gi") : null,
  [highlightTerms]);

  const textRenderer = useCallback(({ str }: { str: string }) => {
    const esc = str.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    if (passage && str.trim().length > 12 && passage.includes(norm(str))) return `<mark>${esc}</mark>`;
    return regex ? esc.replace(regex, "<mark>$1</mark>") : esc;
  }, [regex, passage]);

  const go = (p: number) => setPage(Math.min(Math.max(1, p), numPages || 1));

  return (
    <div ref={box} className="flex h-full flex-col bg-slate-100">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-200 bg-white px-3 py-2">
        <Button variant="ghost" title="Thumbnails" onClick={() => setThumbs((t) => !t)} icon={<LayoutDashboard className="h-4 w-4" />} />
        <Button variant="ghost" title="Previous page" onClick={() => go(page - 1)} disabled={page <= 1} icon={<ChevronLeft className="h-4 w-4" />} />
        <input value={page} onChange={(e) => go(Number(e.target.value) || 1)} className="w-12 rounded border border-slate-300 px-1 py-0.5 text-center text-sm" />
        <span className="text-sm text-slate-500">/ {numPages || "…"}</span>
        <Button variant="ghost" title="Next page" onClick={() => go(page + 1)} disabled={page >= numPages} icon={<ChevronRight className="h-4 w-4" />} />
        <span className="mx-1 h-5 w-px bg-slate-200" />
        <Button variant="ghost" title="Zoom out" onClick={() => setScale((s) => Math.max(0.5, s - 0.15))} icon={<ZoomOut className="h-4 w-4" />} />
        <span className="w-12 text-center text-sm text-slate-600">{Math.round(scale * 100)}%</span>
        <Button variant="ghost" title="Zoom in" onClick={() => setScale((s) => Math.min(3, s + 0.15))} icon={<ZoomIn className="h-4 w-4" />} />
        <span className="mx-1 h-5 w-px bg-slate-200" />
        <form onSubmit={(e) => { e.preventDefault(); void runSearch(query); }} className="flex items-center gap-1">
          <div className="relative">
            <Search className="absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search in document"
              className="w-44 rounded border border-slate-300 py-1 pl-7 pr-2 text-sm" />
          </div>
          {searching ? <span className="text-xs text-slate-500">…</span>
            : query && <span className="text-xs text-slate-500">{matches.length} page{matches.length === 1 ? "" : "s"}</span>}
          {matches.length > 1 && (
            <Button variant="ghost" title="Next match" onClick={() => go(matches.find((m) => m > page) ?? matches[0])}
              icon={<ChevronRight className="h-4 w-4" />} />
          )}
        </form>
        <div className="ml-auto flex gap-1">
          <Button variant="ghost" title="Full screen" icon={full ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}
            onClick={() => (full ? document.exitFullscreen() : box.current?.requestFullscreen())} />
          <Button variant="ghost" title="Download original" onClick={onDownload} icon={<Download className="h-4 w-4" />} />
        </div>
      </div>
      <Document suspense={false} file={file} options={options}
        onLoadError={(e) => onLoadError?.(e)}
        onLoadSuccess={(p) => { setPdf(p as unknown as PdfProxy); setNumPages(p.numPages); }}
        loading={<div className="p-6 text-sm text-slate-500">Loading PDF…</div>}
        error={<div className="p-6 text-sm text-rose-600">The PDF could not be displayed. Use Download to open it.</div>}
        className="flex min-h-0 flex-1">
        {thumbs && numPages > 0 && (
          <div className="w-32 shrink-0 overflow-y-auto border-r border-slate-200 bg-white p-2">
            {Array.from({ length: numPages }, (_, i) => i + 1).map((n) => (
              <LazyThumb key={n} n={n} active={n === page} highlighted={matches.includes(n)} onSelect={setPage} />
            ))}
          </div>
        )}
        <div className="min-w-0 flex-1 overflow-auto p-4">
          {numPages > 0 && <Page key={`${page}-${scale}`} pageNumber={page} scale={scale} customTextRenderer={textRenderer} />}
        </div>
      </Document>
    </div>
  );
}
