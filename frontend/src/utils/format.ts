export function formatDate(value?: string | null, withTime = false): string {
  if (!value) return "—";
  const d = new Date(value.includes("T") || value.endsWith("Z") ? value : value.replace(" ", "T"));
  if (Number.isNaN(d.getTime())) return value;
  return withTime
    ? d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
    : d.toLocaleDateString(undefined, { dateStyle: "medium" });
}

export function formatBytes(n?: number | null): string {
  if (!n && n !== 0) return "—";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(v < 10 && i > 0 ? 1 : 0)} ${units[i]}`;
}

export function formatNumber(n?: number | null): string {
  return n === null || n === undefined ? "—" : n.toLocaleString();
}

export function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Split text into plain / highlighted parts for the given terms (case-insensitive, word-start). */
export function highlightParts(text: string, terms: string[]): { text: string; hit: boolean }[] {
  const clean = terms.map((t) => t.trim()).filter((t) => t.length > 1);
  if (!clean.length) return [{ text, hit: false }];
  const re = new RegExp(`\\b(${clean.sort((a, b) => b.length - a.length).map(escapeRegExp).join("|")})`, "gi");
  const out: { text: string; hit: boolean }[] = [];
  let last = 0;
  for (const m of text.matchAll(re)) {
    const i = m.index ?? 0;
    if (i > last) out.push({ text: text.slice(last, i), hit: false });
    out.push({ text: m[0], hit: true });
    last = i + m[0].length;
  }
  if (last < text.length) out.push({ text: text.slice(last), hit: false });
  return out;
}

// Status pills (brand guide 3.4): colour AND label, never colour alone.
const DONE = "bg-emerald-100 text-pos";
const INFO = "bg-sky-100 text-sky-800";
const NEG = "bg-rose-100 text-neg";
const NEUTRAL = "bg-chip text-muted";
const WARN = "bg-amber-100 text-amber-800";
export const statusColor: Record<string, string> = {
  COMPLETED: DONE,
  APPROVED: DONE,
  PROCESSING: INFO,
  RUNNING: INFO,
  PENDING: NEUTRAL,
  SKIPPED: NEUTRAL,
  CANCELLED: NEUTRAL,
  INTERRUPTED: NEUTRAL,
  SUGGESTED: WARN,
  FAILED: NEG,
  REJECTED: NEG,
};
