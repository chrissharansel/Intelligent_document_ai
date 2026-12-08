import axios, { AxiosError } from "axios";
import type {
  ChatResponse, ChatSession, DashboardStats, DocumentDetails, DocumentSummary, IngestionLog, IngestionStatus,
  Preview, SearchFilters, SearchResponse, Term, User,
} from "../types";

const TOKEN_KEY = "idc.token";

export const tokenStore = {
  get: () => sessionStorage.getItem(TOKEN_KEY),
  set: (t: string) => sessionStorage.setItem(TOKEN_KEY, t),
  clear: () => sessionStorage.removeItem(TOKEN_KEY),
};

/** All calls go to the FastAPI backend under /api. No secrets live in the browser except the user's session token. */
export const http = axios.create({ baseURL: import.meta.env.VITE_API_BASE ?? "/api", timeout: 180_000 });

http.interceptors.request.use((config) => {
  const t = tokenStore.get();
  if (t) config.headers.Authorization = `Bearer ${t}`;
  return config;
});

http.interceptors.response.use(
  (r) => r,
  (error: AxiosError) => {
    if (error.response?.status === 401 && !error.config?.url?.includes("/auth/login")) {
      tokenStore.clear();
      window.dispatchEvent(new Event("idc:unauthorized"));
    }
    return Promise.reject(error);
  },
);

export function errorMessage(e: unknown): string {
  if (axios.isAxiosError(e)) {
    const d = e.response?.data as { detail?: unknown } | undefined;
    if (d?.detail) {
      if (typeof d.detail === "string") return d.detail;
      if (Array.isArray(d.detail)) return d.detail.map((x: { msg?: string }) => x.msg ?? "").join("; ");
    }
    if (e.response?.data instanceof Blob) return `Request failed (${e.response.status})`;
    return e.message;
  }
  return e instanceof Error ? e.message : String(e);
}

function filenameFrom(disposition?: string): string | null {
  if (!disposition) return null;
  const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  if (star) return decodeURIComponent(star[1]);
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  return plain ? plain[1] : null;
}

export const api = {
  // auth
  login: (username: string, password: string) =>
    http.post<{ access_token: string; user: User }>("/auth/login", { username, password }).then((r) => r.data),
  me: () => http.get<User>("/auth/me").then((r) => r.data),
  changePassword: (current_password: string, new_password: string) =>
    http.post("/auth/change-password", { current_password, new_password }).then((r) => r.data),

  // health
  health: (part: "app-db" | "source-db" | "vector-db" | "embedding-model" | "gemini", live = false) =>
    http.get<Record<string, unknown>>(`/health/${part}`, { params: live ? { live: true } : {} }).then((r) => r.data),

  // dashboard
  dashboard: () => http.get<DashboardStats>("/dashboard/statistics").then((r) => r.data),

  // search
  search: (query: string, filters: SearchFilters, top_k?: number) =>
    http.post<SearchResponse>("/search", { query, top_k, ...filters }).then((r) => r.data),
  suggestions: (q: string) =>
    http.get<{ text: string; type: string; detail?: string | null }[]>("/search/suggestions", { params: { q } })
      .then((r) => r.data),
  searchHistory: () =>
    http.get<{ search_id: number; query_text: string; result_count: number; created_date: string }[]>("/search/history")
      .then((r) => r.data),

  // documents
  documents: (params: Record<string, string | number | undefined>) =>
    http.get<{ items: DocumentSummary[]; total: number }>("/documents", { params }).then((r) => r.data),
  facets: () => http.get<Record<string, string[]>>("/documents/facets").then((r) => r.data),
  document: (id: number) => http.get<DocumentDetails>(`/documents/${id}`).then((r) => r.data),
  preview: (id: number) => http.get<Preview>(`/documents/${id}/preview`).then((r) => r.data),
  page: (id: number, page: number) =>
    http.get<{ chunks: { chunk_id: number; text: string; section_heading?: string }[] }>(`/documents/${id}/pages/${page}`)
      .then((r) => r.data),
  /** Original bytes for the in-app PDF viewer (sent with the auth header, never via a URL token). */
  fileBytes: (url: string) =>
    http.get<ArrayBuffer>(url.replace(/^\/api/, ""), { responseType: "arraybuffer" }).then((r) => r.data),
  /** Streams the original file from the read-only source DB and saves it with its original name. */
  download: async (id: number, fallbackName: string) => {
    const r = await http.get<Blob>(`/documents/${id}/download`, { responseType: "blob" });
    const name = filenameFrom(r.headers["content-disposition"] as string | undefined) ?? fallbackName;
    const url = URL.createObjectURL(r.data);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30_000);
  },

  // chat
  chat: (question: string, document_ids: number[], session_id?: string | null) => {
    if (document_ids.length === 1)
      return http.post<ChatResponse>(`/chat/document/${document_ids[0]}`, { question, session_id }).then((r) => r.data);
    if (document_ids.length > 1)
      return http.post<ChatResponse>("/chat/multiple-documents", { question, document_ids, session_id }).then((r) => r.data);
    return http.post<ChatResponse>("/chat", { question, session_id }).then((r) => r.data);
  },
  chatSessions: () => http.get<ChatSession[]>("/chat/sessions").then((r) => r.data),
  chatHistory: (sid: string) =>
    http.get<{ session: ChatSession; messages: { message_id: number; role: string; message_content: string;
      citations?: ChatResponse["citations"] | null }[] }>(`/chat/history/${sid}`).then((r) => r.data),
  deleteChat: (sid: string) => http.delete(`/chat/history/${sid}`).then((r) => r.data),
  chatSuggestions: (ids: number[]) =>
    http.get<string[]>("/chat/suggestions", { params: { document_ids: ids }, paramsSerializer: { indexes: null } })
      .then((r) => r.data),

  // ingestion
  ingestionStatus: () => http.get<IngestionStatus>("/ingestion/status").then((r) => r.data),
  ingestionLogs: (params: Record<string, string | number | undefined>) =>
    http.get<IngestionLog[]>("/ingestion/logs", { params }).then((r) => r.data),
  startIngestion: (body: Record<string, unknown>) =>
    http.post<{ job_id: number }>("/ingestion/start", body).then((r) => r.data),
  ingestSource: (sourceId: string) =>
    http.post(`/ingestion/document/${encodeURIComponent(sourceId)}`, null, { params: { force: true } }).then((r) => r.data),
  retryDocument: (documentId: number) => http.post(`/ingestion/retry/${documentId}`).then((r) => r.data),
  cancelIngestion: () => http.post<{ cancelled: boolean }>("/ingestion/cancel").then((r) => r.data),
  sourceDocuments: (params: Record<string, string | number | undefined>) =>
    http.get<{ total: number; items: { source_document_id: string; document_name: string; document_title?: string;
      document_type?: string; department?: string; status: string; document_id?: number;
      last_modified_date?: string }[] }>("/ingestion/source-documents", { params }).then((r) => r.data),

  // terminology
  terms: (params: Record<string, string | number | undefined>) =>
    http.get<{ items: Term[]; total: number }>("/terminology", { params }).then((r) => r.data),
  createTerm: (body: Partial<Term>) => http.post<Term>("/terminology", body).then((r) => r.data),
  updateTerm: (id: number, body: Partial<Term>) => http.put<Term>(`/terminology/${id}`, body).then((r) => r.data),
  deleteTerm: (id: number) => http.delete(`/terminology/${id}`).then((r) => r.data),
  expand: (q: string) => http.get("/terminology/expand", { params: { q } }).then((r) => r.data),

  // settings
  settings: () => http.get<Record<string, unknown>>("/settings").then((r) => r.data),
  setWeights: (w: Record<string, number>) => http.put("/settings/search-weights", w).then((r) => r.data),
  resetWeights: () => http.delete("/settings/search-weights").then((r) => r.data),
  users: () => http.get<{ user_id: number; username: string; full_name?: string; role: string; departments?: string;
    active: string }[]>("/settings/users").then((r) => r.data),
};
