import { Bot, LoaderCircle, Send, Sparkles, Trash, TriangleExclamationPoint, User } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, errorMessage } from "../../services/api";
import type { ChatMessage, Citation } from "../../types";
import { Button } from "../layout/ui";

let seq = 0;
const uid = () => `m${Date.now()}-${seq++}`;

function CitationChip({ c, onClick }: { c: Citation; onClick: (c: Citation) => void }) {
  return (
    <button onClick={() => onClick(c)} title={c.snippet}
      className="mx-0.5 inline-flex items-center rounded bg-indigo-100 px-1.5 text-xs font-semibold text-indigo-700 align-baseline hover:bg-indigo-200">
      {c.index}
    </button>
  );
}

function AnswerMarkdown({ text, citations, onCite }: { text: string; citations: Citation[]; onCite: (c: Citation) => void }) {
  const byIndex = new Map(citations.map((c) => [c.index, c]));
  const linked = text.replace(/\[(\d{1,3})\]/g, (m, n) => (byIndex.has(Number(n)) ? `[${n}](#cite-${n})` : m));
  return (
    <div className="prose prose-sm max-w-none prose-pre:bg-slate-900 prose-pre:text-slate-100 prose-code:before:content-none prose-code:after:content-none">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
        a: ({ href, children }) => {
          const m = /^#cite-(\d+)$/.exec(href ?? "");
          const c = m ? byIndex.get(Number(m[1])) : undefined;
          if (c) return <CitationChip c={c} onClick={onCite} />;
          return <a href={href} target="_blank" rel="noreferrer noopener">{children}</a>;
        },
      }}>{linked}</ReactMarkdown>
    </div>
  );
}

export function ChatPanel({ documentIds, onCitation, sessionId: initialSession, compact = false, onSession }: {
  documentIds: number[];
  onCitation: (c: Citation) => void;
  sessionId?: string | null;
  compact?: boolean;
  onSession?: (id: string | null) => void;
}) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(initialSession ?? null);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const current = useRef<string | null>(initialSession ?? null);
  const docKey = documentIds.join(",");
  current.current = sessionId;

  // load an existing conversation (not the one this panel is already showing)
  useEffect(() => {
    if (initialSession && initialSession === current.current && messages.length) return;
    setSessionId(initialSession ?? null);
    if (!initialSession) { setMessages([]); return; }
    api.chatHistory(initialSession).then((h) => setMessages(h.messages.map((m) => ({
      id: `h${m.message_id}`, role: m.role === "user" ? "user" : "assistant", content: m.message_content,
      citations: m.citations ?? [],
    })))).catch((e) => setError(errorMessage(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialSession]);

  // a different document selection starts a new conversation
  useEffect(() => {
    if (!initialSession) { setMessages([]); setSessionId(null); }
    api.chatSuggestions(documentIds).then(setSuggestions).catch(() => setSuggestions([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docKey]);

  useEffect(() => { void end.current?.scrollIntoView({ behavior: "smooth" }); }, [messages]);

  async function ask(question: string) {
    const q = question.trim();
    if (!q || busy) return;
    setInput("");
    setError(null);
    const pendingId = uid();
    setMessages((m) => [...m, { id: uid(), role: "user", content: q }, { id: pendingId, role: "assistant", content: "", pending: true }]);
    setBusy(true);
    try {
      const r = await api.chat(q, documentIds, sessionId);
      setSessionId(r.session_id);
      onSession?.(r.session_id);
      setMessages((m) => m.map((x) => x.id === pendingId ? {
        id: pendingId, role: "assistant", content: r.answer, citations: r.citations, sources: r.sources,
        follow_up_questions: r.follow_up_questions, error: r.error,
      } : x));
    } catch (e) {
      setMessages((m) => m.filter((x) => x.id !== pendingId));
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function clear() {
    if (sessionId) {
      try { await api.deleteChat(sessionId); } catch (e) { setError(errorMessage(e)); return; }
    }
    setMessages([]);
    setSessionId(null);
    onSession?.(null);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    void ask(input);
  }

  const last = messages[messages.length - 1];
  return (
    <div className="flex h-full flex-col bg-white">
      <div className="flex items-center justify-between border-b border-slate-200 px-4 py-2.5">
        <div className="flex items-center gap-2 text-sm font-semibold text-slate-800">
          <Sparkles className="h-4 w-4 text-indigo-500" /> Gemini document assistant
        </div>
        <Button variant="ghost" icon={<Trash className="h-4 w-4" />} onClick={() => void clear()} disabled={!messages.length || busy}>
          Clear
        </Button>
      </div>

      <div className={`flex-1 space-y-4 overflow-y-auto ${compact ? "p-3" : "p-5"}`}>
        {messages.length === 0 && (
          <div className="py-6 text-center">
            <Bot className="mx-auto h-10 w-10 text-indigo-300" />
            <p className="mt-2 text-sm text-slate-600">
              {documentIds.length ? "Ask anything about the selected document" + (documentIds.length > 1 ? "s" : "") + "."
                : "Ask a question across all documents you can access."}
            </p>
            <p className="text-xs text-slate-400">Answers come only from retrieved document content, with citations.</p>
            <div className="mt-4 flex flex-wrap justify-center gap-2">
              {suggestions.map((s) => (
                <button key={s} onClick={() => void ask(s)}
                  className="rounded-full border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:border-indigo-300 hover:text-indigo-700">
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <div key={m.id} className={`flex gap-3 ${m.role === "user" ? "justify-end" : ""}`}>
            {m.role === "assistant" && <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-indigo-100"><Bot className="h-4 w-4 text-indigo-600" /></div>}
            <div className={`max-w-[85%] rounded-2xl px-4 py-2.5 text-sm ${m.role === "user" ? "bg-indigo-600 text-white" : "bg-slate-50 text-slate-800"}`}>
              {m.pending ? (
                <span className="flex items-center gap-2 text-slate-500"><LoaderCircle className="h-4 w-4 animate-spin" /> Searching the documents…</span>
              ) : m.role === "user" ? <p className="whitespace-pre-wrap">{m.content}</p> : (
                <>
                  {m.error && <div className="mb-2 flex items-center gap-1.5 text-xs text-amber-700"><TriangleExclamationPoint className="h-3.5 w-3.5" /> AI service issue</div>}
                  <AnswerMarkdown text={m.content} citations={m.citations ?? []} onCite={onCitation} />
                  {(m.citations?.length ?? 0) > 0 && (
                    <div className="mt-3 space-y-1 border-t border-slate-200 pt-2">
                      {m.citations!.map((c) => (
                        <button key={c.index} onClick={() => onCitation(c)}
                          className="block w-full truncate text-left text-xs text-slate-600 hover:text-indigo-700">
                          <span className="font-semibold text-indigo-700">[{c.index}]</span> {c.document_name}
                          {c.page_number != null && ` · ${c.page_label ?? "Page"} ${c.page_number}`}
                          {c.section_heading && ` · ${c.section_heading}`}
                        </button>
                      ))}
                    </div>
                  )}
                  {m.error && (m.sources?.length ?? 0) > 0 && (
                    <div className="mt-3 space-y-1 border-t border-slate-200 pt-2">
                      <div className="text-xs font-medium text-slate-500">Relevant passages</div>
                      {m.sources!.map((s) => (
                        <button key={s.chunk_id} onClick={() => onCitation(s)} className="block w-full text-left text-xs text-slate-600 hover:text-indigo-700">
                          {s.document_name}{s.page_number != null && ` · ${s.page_label ?? "Page"} ${s.page_number}`}: {s.snippet.slice(0, 120)}…
                        </button>
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
            {m.role === "user" && <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-slate-200"><User className="h-4 w-4 text-slate-600" /></div>}
          </div>
        ))}
        {last && last.role === "assistant" && !last.pending && (last.follow_up_questions?.length ?? 0) > 0 && (
          <div className="flex flex-wrap gap-2 pl-10">
            {last.follow_up_questions!.map((q) => (
              <button key={q} onClick={() => void ask(q)}
                className="rounded-full border border-indigo-200 bg-indigo-50 px-3 py-1 text-xs text-indigo-700 hover:bg-indigo-100">{q}</button>
            ))}
          </div>
        )}
        {error && <div className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
        <div ref={end} />
      </div>

      <form onSubmit={submit} className="border-t border-slate-200 p-3">
        <div className="flex items-end gap-2">
          <textarea value={input} onChange={(e) => setInput(e.target.value)} rows={2}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void ask(input); } }}
            placeholder="Ask a question, request a summary, or compare documents…"
            className="flex-1 resize-none rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none" />
          <Button type="submit" variant="primary" loading={busy} disabled={!input.trim()} icon={<Send className="h-4 w-4" />}>Send</Button>
        </div>
      </form>
    </div>
  );
}
