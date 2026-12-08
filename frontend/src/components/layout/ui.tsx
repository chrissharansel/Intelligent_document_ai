import { Inbox, LoaderCircle, TriangleExclamationPoint } from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { highlightParts, statusColor } from "../../utils/format";

type Variant = "primary" | "secondary" | "ghost" | "danger";

// Brand guide section 6: primary = red-action pill (one per view), secondary/ghost = outlined pills.
const variants: Record<Variant, string> = {
  primary: "btn-primary-lift bg-brand-action text-white font-bold hover:bg-brand-action-hover disabled:bg-rose-200",
  secondary: "bg-transparent text-ink border border-line hover:border-slate-300 hover:bg-paper-soft disabled:text-faint",
  ghost: "text-muted hover:bg-chip hover:text-ink disabled:text-slate-300",
  danger: "bg-transparent text-neg border border-rose-200 hover:bg-tint-red disabled:text-rose-300",
};

export function Button({ variant = "secondary", loading, icon, children, className = "", ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; loading?: boolean; icon?: ReactNode }) {
  return (
    <button
      {...rest}
      disabled={rest.disabled || loading}
      className={`inline-flex items-center justify-center gap-1.5 rounded-full px-4 py-1.5 text-sm font-semibold
        transition-colors duration-200 disabled:cursor-not-allowed ${variants[variant]} ${className}`}
    >
      {loading ? <LoaderCircle className="h-4 w-4 animate-spin" /> : icon}
      {children}
    </button>
  );
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  // White, 1px hairline, 14px radius; borders over shadows.
  return <div className={`rounded-[14px] border border-line bg-white ${className}`}>{children}</div>;
}

export function Badge({ children, tone }: { children: ReactNode; tone?: string }) {
  const cls = tone ?? (typeof children === "string" ? statusColor[children] : undefined) ?? "bg-slate-100 text-slate-700";
  return <span className={`inline-flex items-center rounded-full px-[11px] py-1 text-[0.73rem] font-bold leading-none ${cls}`}>{children}</span>;
}

export function Spinner({ label }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 p-6 text-sm text-muted" role="status">
      <LoaderCircle className="h-5 w-5 animate-spin text-brand-red" /> {label ?? "Loading…"}
    </div>
  );
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-tint-red p-3 text-sm text-neg" role="alert">
      <TriangleExclamationPoint className="mt-0.5 h-4 w-4 shrink-0" />
      <div className="flex-1">{message}</div>
      {onRetry && <button className="font-medium underline" onClick={onRetry}>Retry</button>}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    // Empty state: centred icon + one-line title + hint/action.
    <div className="rounded-[14px] border border-dashed border-slate-300 bg-paper-soft p-10 text-center">
      <Inbox className="mx-auto mb-2 h-8 w-8 text-faint" aria-hidden />
      <p className="font-bold text-ink">{title}</p>
      {children && <div className="mt-1 text-sm text-muted">{children}</div>}
    </div>
  );
}

export function Highlight({ text, terms }: { text: string; terms: string[] }) {
  return (
    <>
      {highlightParts(text, terms).map((p, i) =>
        p.hit ? <mark key={i} className="rounded bg-yellow-200 px-0.5">{p.text}</mark> : <span key={i}>{p.text}</span>)}
    </>
  );
}

export function PageHeader({ title, subtitle, actions, eyebrow = "Document Copilot" }: {
  title: string; subtitle?: string; actions?: ReactNode; eyebrow?: string;
}) {
  return (
    <div className="mb-7 flex flex-wrap items-end justify-between gap-3">
      <div>
        <div className="eyebrow mb-2">{eyebrow}</div>
        <h1 className="section-title">{title}</h1>
        {subtitle && <p className="mt-1.5 max-w-[56ch] text-[13.5px] text-muted">{subtitle}</p>}
      </div>
      {actions && <div className="flex gap-2">{actions}</div>}
    </div>
  );
}

export function Select({ value, onChange, options, placeholder, className = "" }: {
  value: string; onChange: (v: string) => void; options: string[]; placeholder: string; className?: string;
}) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)}
      className={`rounded-lg border border-line bg-paper-soft px-2.5 py-1.5 text-sm text-ink ${className}`}>
      <option value="">{placeholder}</option>
      {options.map((o) => <option key={o} value={o}>{o}</option>)}
    </select>
  );
}

/** "So what" note: the action a finding implies (brand guide section 6). */
export function SoWhat({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="so-what p-4">
      <p className="font-bold text-ink">{title}</p>
      <div className="mt-0.5 text-[13px] text-muted">{children}</div>
    </div>
  );
}

/** Small uppercase kicker followed by a hairline. */
export function Kicker({ children }: { children: ReactNode }) {
  return <div className="kicker mb-3">{children}</div>;
}
