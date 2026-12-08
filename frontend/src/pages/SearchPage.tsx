import { Funnel, Sparkles, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ResultCard } from "../components/search/ResultCard";
import { SearchBar } from "../components/search/SearchBar";
import { Badge, Button, Empty, ErrorBox, PageHeader, Select, Spinner } from "../components/layout/ui";
import { useAsync } from "../hooks/useAsync";
import { api, errorMessage } from "../services/api";
import type { SearchFilters, SearchResponse } from "../types";

const EXAMPLES = ["ESS", "API integration", "Find the document explaining jobs taking too much time", "RAG", "PO approval"];

export default function SearchPage() {
  const [params, setParams] = useSearchParams();
  const query = params.get("q") ?? "";
  const filters: SearchFilters = {
    document_type: params.get("type") || undefined, department: params.get("dept") || undefined,
    category: params.get("cat") || undefined, file_extension: params.get("ext") || undefined,
  };
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [warming, setWarming] = useState<string | null>(null);
  const [showFilters, setShowFilters] = useState(false);
  const facets = useAsync(api.facets, []);
  const history = useAsync(api.searchHistory, []);
  const filterKey = JSON.stringify(filters);

  useEffect(() => {
    if (!query) { setResult(null); return; }
    let cancelled = false;
    setLoading(true);
    setError(null);
    setWarming(null);
    api.search(query, filters, undefined, (m) => { if (!cancelled) setWarming(m); })
      .then((r) => { if (!cancelled) { setResult(r); void history.reload(true); } })
      .catch((e) => !cancelled && setError(errorMessage(e)))
      .finally(() => { if (!cancelled) { setLoading(false); setWarming(null); } });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, filterKey]);

  function update(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value); else next.delete(key);
    setParams(next);
  }

  const activeFilters = Object.values(filters).filter(Boolean).length;
  const interp = result?.interpretation;

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader title="Intelligent Search"
        subtitle="Natural language, abbreviations, full forms, synonyms and keywords — all in one search" />
      <SearchBar initial={query} onSearch={(q) => update("q", q)}
        history={[...new Set((history.data ?? []).map((h) => h.query_text))]} />

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button variant="ghost" icon={<Funnel className="h-4 w-4" />} onClick={() => setShowFilters((s) => !s)}>
          Filters{activeFilters ? ` (${activeFilters})` : ""}
        </Button>
        {!query && EXAMPLES.map((e) => (
          <button key={e} onClick={() => update("q", e)}
            className="rounded-full border border-slate-200 bg-white px-3 py-1 text-xs text-slate-600 hover:border-indigo-300 hover:text-indigo-700">
            {e}
          </button>
        ))}
      </div>

      {showFilters && (
        <div className="mt-3 flex flex-wrap gap-2 rounded-xl border border-slate-200 bg-white p-3">
          <Select value={filters.document_type ?? ""} onChange={(v) => update("type", v)} placeholder="Any type"
            options={facets.data?.document_type ?? []} />
          <Select value={filters.department ?? ""} onChange={(v) => update("dept", v)} placeholder="Any department"
            options={facets.data?.department ?? []} />
          <Select value={filters.category ?? ""} onChange={(v) => update("cat", v)} placeholder="Any category"
            options={facets.data?.category ?? []} />
          <Select value={filters.file_extension ?? ""} onChange={(v) => update("ext", v)} placeholder="Any format"
            options={facets.data?.file_extension ?? []} />
          {activeFilters > 0 && (
            <Button variant="ghost" icon={<X className="h-4 w-4" />}
              onClick={() => setParams(query ? { q: query } : {})}>Clear filters</Button>
          )}
        </div>
      )}

      {interp && (interp.acronyms.length > 0 || interp.full_forms.length > 0 || interp.synonyms.length > 0) && (
        <div className="mt-4 flex flex-wrap items-center gap-2 rounded-xl bg-indigo-50 px-4 py-3 text-sm text-indigo-900">
          <Sparkles className="h-4 w-4" /> <span className="font-medium">Understood as:</span>
          {interp.acronyms.map((a) => (
            <Badge key={a.acronym} tone={a.ambiguous ? "bg-amber-100 text-amber-800" : "bg-white text-indigo-800"}>
              {a.acronym} = {a.meanings.filter((m) => m.chosen).map((m) => m.expansion).join(" / ")
                || `${a.meanings.map((m) => m.expansion).join(" or ")} (ambiguous)`}
            </Badge>
          ))}
          {interp.full_forms.map((f) => (
            <Badge key={f.acronym} tone="bg-white text-indigo-800">{f.phrase} = {f.acronym}</Badge>
          ))}
          {interp.synonyms.slice(0, 4).map((s) => (
            <Badge key={s.normalized} tone="bg-white text-slate-700">≈ {s.phrase}</Badge>
          ))}
        </div>
      )}

      <div className="mt-6 space-y-4">
        {loading && <Spinner label={warming ? "The search index is loading after a restart — retrying automatically…" : "Searching…"} />}
        {error && <ErrorBox message={error} />}
        {!loading && result && (
          <p className="text-sm text-slate-500">{result.total} result{result.total === 1 ? "" : "s"} in {result.took_ms} ms</p>
        )}
        {!loading && result?.results.map((r) => <ResultCard key={r.document_id} r={r} query={query} />)}
        {!loading && result && result.total === 0 && (
          <Empty title="No matching documents">Try different words, an abbreviation or its full form, or remove filters.</Empty>
        )}
      </div>
    </div>
  );
}
