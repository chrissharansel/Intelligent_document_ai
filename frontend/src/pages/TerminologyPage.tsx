import { Check, Pencil, Plus, Search, Sparkles, Trash, X } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Badge, Button, Card, ErrorBox, PageHeader, Select, Spinner } from "../components/layout/ui";
import { useAuth } from "../context/AuthContext";
import { useAsync, useDebounced } from "../hooks/useAsync";
import { api, errorMessage } from "../services/api";
import type { Interpretation, Term } from "../types";

type Draft = { original_term: string; expanded_term: string; term_type: Term["term_type"]; context_keywords: string };
const EMPTY: Draft = { original_term: "", expanded_term: "", term_type: "ACRONYM", context_keywords: "" };

export default function TerminologyPage() {
  const { isAdmin } = useAuth();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [source, setSource] = useState("");
  const [type, setType] = useState("");
  const q = useDebounced(search, 250);
  const { data, loading, error, reload } = useAsync(
    () => api.terms({ search: q || undefined, status: status || undefined, source: source || undefined,
                      term_type: type || undefined, limit: 300 }), [q, status, source, type]);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [editing, setEditing] = useState<number | null>(null);
  const [edit, setEdit] = useState<Draft>(EMPTY);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [probe, setProbe] = useState("");
  const [probeResult, setProbeResult] = useState<Interpretation | null>(null);

  async function act(label: string, fn: () => Promise<unknown>) {
    setBusy(label);
    setMsg(null);
    try { await fn(); await reload(true); } catch (e) { setMsg(errorMessage(e)); } finally { setBusy(null); }
  }

  function add(e: FormEvent) {
    e.preventDefault();
    void act("add", async () => {
      await api.createTerm({ ...draft, context_keywords: draft.context_keywords || null });
      setDraft(EMPTY);
    });
  }

  return (
    <div>
      <PageHeader title="Terminology Manager"
        subtitle="Abbreviations, full forms and synonyms used by search and chat. Automatically extracted terms wait here for review." />

      <div className="grid gap-4 lg:grid-cols-3">
        {isAdmin && (
          <Card className="p-5 lg:col-span-2">
            <h2 className="mb-3 font-semibold">Add mapping</h2>
            <form onSubmit={add} className="grid gap-2 md:grid-cols-[1fr_2fr_auto]">
              <input required value={draft.original_term} onChange={(e) => setDraft({ ...draft, original_term: e.target.value })}
                placeholder={draft.term_type === "ACRONYM" ? "Abbreviation, e.g. ESS" : "Term, e.g. long running"}
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm" />
              <input required value={draft.expanded_term} onChange={(e) => setDraft({ ...draft, expanded_term: e.target.value })}
                placeholder={draft.term_type === "ACRONYM" ? "Full form, e.g. Enterprise Scheduler Service" : "Synonym, e.g. taking too much time"}
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm" />
              <Select value={draft.term_type} onChange={(v) => setDraft({ ...draft, term_type: (v || "ACRONYM") as Term["term_type"] })}
                placeholder="Type" options={["ACRONYM", "SYNONYM", "TERM"]} />
              <input value={draft.context_keywords} onChange={(e) => setDraft({ ...draft, context_keywords: e.target.value })}
                placeholder="Context keywords for disambiguation (comma separated, optional)"
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm md:col-span-2" />
              <Button type="submit" variant="primary" loading={busy === "add"} icon={<Plus className="h-4 w-4" />}>Add</Button>
            </form>
          </Card>
        )}
        <Card className="p-5">
          <h2 className="mb-3 flex items-center gap-2 font-semibold"><Sparkles className="h-4 w-4 text-indigo-500" /> Test interpretation</h2>
          <form onSubmit={(e) => { e.preventDefault(); if (probe.trim()) api.expand(probe).then(setProbeResult).catch((x) => setMsg(errorMessage(x))); }}
            className="flex gap-2">
            <input value={probe} onChange={(e) => setProbe(e.target.value)} placeholder="e.g. PO approval for supplier"
              className="flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-sm" />
            <Button type="submit">Test</Button>
          </form>
          {probeResult && (
            <div className="mt-3 space-y-1 text-sm">
              <div className="text-slate-500">Expanded: <span className="text-slate-800">{probeResult.expanded_query}</span></div>
              {probeResult.acronyms.map((a) => (
                <div key={a.acronym}><strong>{a.acronym}</strong>: {a.meanings.map((m) => `${m.expansion}${m.chosen ? " ✓" : ""}`).join(" | ")}
                  {a.ambiguous && <Badge tone="ml-1 bg-amber-100 text-amber-800">ambiguous</Badge>}</div>
              ))}
              {probeResult.full_forms.map((f) => <div key={f.acronym}>{f.phrase} → <strong>{f.acronym}</strong></div>)}
              {probeResult.synonyms.slice(0, 5).map((s) => <div key={s.normalized}>≈ {s.phrase}</div>)}
            </div>
          )}
        </Card>
      </div>

      <div className="mt-6 flex flex-wrap items-center gap-2">
        <div className="relative">
          <Search className="absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
          <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search terms"
            className="w-60 rounded-lg border border-slate-300 py-1.5 pl-7 pr-2 text-sm" />
        </div>
        <Select value={status} onChange={setStatus} placeholder="Any status" options={["APPROVED", "SUGGESTED", "REJECTED"]} />
        <Select value={source} onChange={setSource} placeholder="Any source" options={["ADMIN", "AUTO", "SEED"]} />
        <Select value={type} onChange={setType} placeholder="Any type" options={["ACRONYM", "SYNONYM", "TERM"]} />
        <Button variant="ghost" onClick={() => { setStatus("SUGGESTED"); setSource("AUTO"); }}>Review suggestions</Button>
        <span className="ml-auto text-sm text-slate-500">{data?.total ?? 0} mappings</span>
      </div>
      {msg && <div className="mt-3"><ErrorBox message={msg} /></div>}
      {error && <div className="mt-3"><ErrorBox message={error} /></div>}
      {loading && !data ? <Spinner /> : (
        <Card className="mt-3 overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase text-slate-500">
              <tr><th className="px-4 py-2">Term</th><th>Expansion / synonym</th><th>Type</th><th>Source</th><th>Scope</th>
                <th>Confidence</th><th>Status</th><th className="px-4 text-right">Actions</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {(data?.items ?? []).map((t) => editing === t.term_id ? (
                <tr key={t.term_id} className="bg-indigo-50/40">
                  <td className="px-4 py-2"><input value={edit.original_term} onChange={(e) => setEdit({ ...edit, original_term: e.target.value })}
                    className="w-28 rounded border border-slate-300 px-2 py-1" /></td>
                  <td><input value={edit.expanded_term} onChange={(e) => setEdit({ ...edit, expanded_term: e.target.value })}
                    className="w-full rounded border border-slate-300 px-2 py-1" /></td>
                  <td colSpan={5}><input value={edit.context_keywords} onChange={(e) => setEdit({ ...edit, context_keywords: e.target.value })}
                    placeholder="context keywords" className="w-full rounded border border-slate-300 px-2 py-1" /></td>
                  <td className="px-4 text-right">
                    <Button variant="ghost" icon={<Check className="h-4 w-4" />} loading={busy === `e${t.term_id}`}
                      onClick={() => void act(`e${t.term_id}`, async () => {
                        await api.updateTerm(t.term_id, { original_term: edit.original_term, expanded_term: edit.expanded_term,
                          context_keywords: edit.context_keywords || null });
                        setEditing(null);
                      })} />
                    <Button variant="ghost" icon={<X className="h-4 w-4" />} onClick={() => setEditing(null)} />
                  </td>
                </tr>
              ) : (
                <tr key={t.term_id} className="hover:bg-slate-50">
                  <td className="px-4 py-2 font-semibold">{t.original_term}</td>
                  <td title={t.example_context ?? ""}>{t.expanded_term}
                    {t.example_context && <div className="max-w-md truncate text-xs text-slate-400">“{t.example_context}”</div>}</td>
                  <td>{t.term_type}</td>
                  <td>{t.source}</td>
                  <td className="max-w-40 truncate text-xs">{t.document_name ?? "Global"}</td>
                  <td>{Math.round(t.confidence * 100)}%</td>
                  <td><Badge>{t.status}</Badge></td>
                  <td className="whitespace-nowrap px-4 text-right">
                    {isAdmin && (
                      <>
                        {t.status !== "APPROVED" && <Button variant="ghost" title="Approve" icon={<Check className="h-4 w-4 text-emerald-600" />}
                          loading={busy === `a${t.term_id}`} onClick={() => void act(`a${t.term_id}`, () => api.updateTerm(t.term_id, { status: "APPROVED" }))} />}
                        {t.status !== "REJECTED" && <Button variant="ghost" title="Reject" icon={<X className="h-4 w-4 text-rose-600" />}
                          loading={busy === `j${t.term_id}`} onClick={() => void act(`j${t.term_id}`, () => api.updateTerm(t.term_id, { status: "REJECTED" }))} />}
                        <Button variant="ghost" title="Edit" icon={<Pencil className="h-4 w-4" />}
                          onClick={() => { setEditing(t.term_id); setEdit({ original_term: t.original_term, expanded_term: t.expanded_term,
                            term_type: t.term_type, context_keywords: t.context_keywords ?? "" }); }} />
                        <Button variant="ghost" title="Remove" icon={<Trash className="h-4 w-4" />} loading={busy === `d${t.term_id}`}
                          onClick={() => { if (confirm(`Remove ${t.original_term} = ${t.expanded_term}?`)) void act(`d${t.term_id}`, () => api.deleteTerm(t.term_id)); }} />
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  );
}
