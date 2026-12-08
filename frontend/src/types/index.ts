export type Role = "ADMIN" | "USER";

export interface User {
  user_id: number;
  username: string;
  role: Role;
  full_name?: string | null;
  departments?: string[] | null;
}

export interface DocumentSummary {
  document_id: number;
  source_document_id: string | null;
  document_name: string;
  document_title?: string | null;
  document_description?: string | null;
  document_type?: string | null;
  file_extension?: string | null;
  mime_type?: string | null;
  file_size?: number | null;
  department?: string | null;
  category?: string | null;
  version?: string | null;
  revision?: number;
  ingestion_status: string;
  processing_status?: string | null;
  total_chunks: number;
  total_pages?: number | null;
  embedding_model?: string | null;
  embedding_dimension?: number | null;
  ocr_used?: string;
  created_date?: string;
  updated_date?: string;
  last_ingested_date?: string | null;
  source_modified_date?: string | null;
  error_message?: string | null;
  retry_count?: number;
  metadata?: Record<string, unknown> | null;
  uvs_only?: boolean;
}

export interface DocumentDetails extends DocumentSummary {
  terms: { term_id: number; original_term: string; expanded_term: string; status: string; confidence: number }[];
  sections: string[];
}

export interface Meaning {
  expansion: string;
  normalized: string;
  weight: number;
  chosen: boolean;
}

export interface Interpretation {
  original: string;
  expanded_query: string;
  acronyms: { acronym: string; ambiguous: boolean; resolved_by: string; meanings: Meaning[] }[];
  full_forms: { phrase: string; normalized: string; acronym: string }[];
  synonyms: { phrase: string; normalized: string; matched: string }[];
}

export interface SearchResult {
  document_id: number;
  source_document_id: string | null;
  document_name: string;
  document_title?: string | null;
  document_description?: string | null;
  document_type?: string | null;
  department?: string | null;
  category?: string | null;
  file_extension?: string | null;
  last_modified_date?: string | null;
  relevance_score: number;
  score_breakdown: Record<string, number>;
  snippet: string;
  page_number?: number | null;
  section_heading?: string | null;
  chunk_id: number;
  matched_pages: number[];
  match_reasons: string[];
  highlight_terms: string[];
}

export interface SearchResponse {
  query: string;
  interpretation: Interpretation;
  results: SearchResult[];
  total: number;
  took_ms: number;
}

export interface SearchFilters {
  document_type?: string;
  department?: string;
  category?: string;
  file_extension?: string;
}

export interface Citation {
  index: number;
  document_id: number;
  document_name: string;
  page_number?: number | null;
  page_label?: string;
  section_heading?: string | null;
  chunk_id: number;
  snippet: string;
}

export interface ChatResponse {
  session_id: string;
  message_id: number;
  answer: string;
  citations: Citation[];
  sources: Citation[];
  follow_up_questions: string[];
  mode: string;
  grounded: boolean;
  error?: string | null;
  retrieval_query?: string;
  interpretation?: Interpretation | null;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  sources?: Citation[];
  follow_up_questions?: string[];
  error?: string | null;
  pending?: boolean;
}

export interface ChatSession {
  session_id: string;
  session_title: string;
  document_id?: number | null;
  document_ids?: number[] | null;
  updated_date: string;
}

export interface Term {
  term_id: number;
  document_id?: number | null;
  document_name?: string | null;
  original_term: string;
  expanded_term: string;
  normalized_term: string;
  term_type: "ACRONYM" | "SYNONYM" | "TERM";
  confidence: number;
  status: "APPROVED" | "SUGGESTED" | "REJECTED";
  source: "ADMIN" | "AUTO" | "SEED";
  context_keywords?: string | null;
  example_context?: string | null;
  created_by?: string | null;
  updated_date?: string;
}

export interface IngestionJob {
  job_id: number;
  job_type: string;
  status: string;
  total_documents: number;
  processed_documents: number;
  succeeded: number;
  failed: number;
  skipped: number;
  current_document?: string | null;
  started_by?: string | null;
  started_at: string;
  completed_at?: string | null;
  error_message?: string | null;
}

export interface IngestionStatus {
  source_documents: number | null;
  source_error?: string | null;
  indexed_documents: number;
  pending_documents: number;
  processing_documents: number;
  failed_documents: number;
  skipped_documents: number;
  total_chunks: number;
  total_embeddings: number;
  status_counts: Record<string, number>;
  current_job?: IngestionJob | null;
  progress_percent?: number | null;
  recent_jobs: IngestionJob[];
  busy: boolean;
  failed: { document_id: number; source_document_id: string; document_name: string; error_message?: string;
            retry_count?: number; updated_date?: string }[];
}

export interface IngestionLog {
  log_id: number;
  job_id?: number | null;
  source_document_id?: string | null;
  document_id?: number | null;
  processing_stage: string;
  status: string;
  error_message?: string | null;
  started_at: string;
  completed_at?: string | null;
}

export interface DashboardStats {
  total_documents: number | null;
  indexed_documents: number;
  failed_documents: number;
  pending_documents: number;
  skipped_documents: number;
  total_chunks: number;
  total_embeddings: number;
  source_error?: string | null;
  search_activity: { date: string; searches: number }[];
  total_searches: number;
  recent_documents: { document_id: number; document_name: string; document_title?: string | null;
                      file_extension?: string | null; last_accessed: string }[];
  document_types: { file_extension: string; count: number }[];
  ingestion_status: Record<string, number>;
  current_job?: IngestionJob | null;
}

export type Preview =
  | { kind: "pdf"; content_url: string; document_name: string; total_pages?: number | null }
  | { kind: "html"; html: string; document_name: string }
  | { kind: "slides"; slides: Slide[]; document_name: string }
  | { kind: "sheets"; sheets: Sheet[]; document_name: string }
  | { kind: "text"; text: string; truncated?: boolean; document_name: string }
  | { kind: "extracted"; pages: { page_number: number; blocks: { section_heading?: string | null; text: string }[] }[];
      note?: string; warning?: string; document_name: string };

export interface Slide {
  number: number;
  title?: string | null;
  blocks: ({ type: "text" | "bullets"; items: string[] } | { type: "table"; rows: string[][] })[];
  notes?: string | null;
}

export interface Sheet {
  index: number;
  name: string;
  rows: string[][];
  truncated: boolean;
}

/** Where the viewer should jump to (from a search result or a chat citation). */
export interface ViewerTarget {
  page?: number | null;
  section?: string | null;
  highlight?: string | null;
  nonce: number;
}
