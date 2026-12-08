import { ClockArrowUp, Search, Sparkles } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useDebounced } from "../../hooks/useAsync";
import { api } from "../../services/api";

interface Suggestion { text: string; type: string; detail?: string | null }

export function SearchBar({ initial, onSearch, history }: {
  initial: string; onSearch: (q: string) => void; history: string[];
}) {
  const [q, setQ] = useState(initial);
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Suggestion[]>([]);
  const [active, setActive] = useState(-1);
  const debounced = useDebounced(q, 200);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => { setQ(initial); }, [initial]);

  useEffect(() => {
    let cancelled = false;
    api.suggestions(debounced).then((s) => !cancelled && setItems(s)).catch(() => !cancelled && setItems([]));
    return () => { cancelled = true; };
  }, [debounced]);

  useEffect(() => {
    const close = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  const list: Suggestion[] = [
    ...(q ? [] : history.slice(0, 5).map((h) => ({ text: h, type: "history" }))),
    ...items,
  ].slice(0, 10);

  function submit(text: string) {
    const t = text.trim();
    if (!t) return;
    setQ(t);
    setOpen(false);
    onSearch(t);
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    submit(active >= 0 && list[active] ? list[active].text : q);
  }

  return (
    <div ref={box} className="relative">
      <form onSubmit={onSubmit}>
        <Search className="pointer-events-none absolute left-4 top-1/2 h-5 w-5 -translate-y-1/2 text-slate-400" />
        <input
          value={q}
          onChange={(e) => { setQ(e.target.value); setOpen(true); setActive(-1); }}
          onFocus={() => setOpen(true)}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => Math.min(a + 1, list.length - 1)); }
            if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => Math.max(a - 1, -1)); }
            if (e.key === "Escape") setOpen(false);
          }}
          placeholder="Search anything across your documents..."
          className="w-full rounded-[14px] border border-slate-300 bg-white py-4 pl-12 pr-28 text-base border-line
            focus:border-brand-red focus:outline-none focus:ring-4 focus:ring-tint-red"
        />
        <button type="submit"
          className="btn-primary-lift absolute right-2 top-1/2 -translate-y-1/2 rounded-full bg-brand-action px-5 py-2 text-sm font-bold text-white hover:bg-brand-action-hover">
          Search
        </button>
      </form>
      {open && list.length > 0 && (
        <ul className="absolute z-20 mt-2 w-full overflow-hidden rounded-xl border border-slate-200 bg-white shadow-lg">
          {list.map((s, i) => (
            <li key={`${s.type}-${s.text}-${i}`}>
              <button type="button" onMouseDown={(e) => e.preventDefault()} onClick={() => submit(s.text)}
                className={`flex w-full items-center gap-3 px-4 py-2 text-left text-sm ${i === active ? "bg-indigo-50" : "hover:bg-slate-50"}`}>
                {s.type === "history" ? <ClockArrowUp className="h-4 w-4 text-slate-400" /> : <Sparkles className="h-4 w-4 text-indigo-400" />}
                <span className="font-medium text-slate-800">{s.text}</span>
                {s.detail && <span className="text-slate-500">— {s.detail}</span>}
                <span className="ml-auto text-xs uppercase tracking-wide text-slate-400">{s.type.replace("_", " ")}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
