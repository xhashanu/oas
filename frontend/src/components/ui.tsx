import React from "react";

const BADGE_VARIANTS: Record<string, string> = {
  active: "bg-emerald-100 text-emerald-800 border-emerald-200",
  approved: "bg-emerald-100 text-emerald-800 border-emerald-200",
  completed: "bg-emerald-100 text-emerald-800 border-emerald-200",
  sent: "bg-blue-100 text-blue-800 border-blue-200",
  qualified: "bg-emerald-100 text-emerald-800 border-emerald-200",
  won: "bg-emerald-100 text-emerald-800 border-emerald-200",
  positive: "bg-emerald-100 text-emerald-800 border-emerald-200",
  pending: "bg-amber-100 text-amber-800 border-amber-200",
  queued: "bg-amber-100 text-amber-800 border-amber-200",
  queued_send: "bg-indigo-100 text-indigo-800 border-indigo-200",
  needs_review: "bg-amber-100 text-amber-800 border-amber-200",
  needs_reauth: "bg-rose-100 text-rose-800 border-rose-200",
  running: "bg-sky-100 text-sky-800 border-sky-200",
  sending: "bg-sky-100 text-sky-800 border-sky-200",
  rejected: "bg-rose-100 text-rose-800 border-rose-200",
  failed: "bg-rose-100 text-rose-800 border-rose-200",
  dead_letter: "bg-rose-100 text-rose-800 border-rose-200",
  paused: "bg-orange-100 text-orange-800 border-orange-200",
  suppressed: "bg-slate-200 text-slate-700 border-slate-300",
  opt_out: "bg-rose-100 text-rose-800 border-rose-200",
  hard_bounce: "bg-rose-100 text-rose-800 border-rose-200",
  feature_request: "bg-indigo-100 text-indigo-800 border-indigo-200",
  question: "bg-amber-100 text-amber-800 border-amber-200",
};

export function StatusBadge({ value }: { value: string }) {
  const cls = BADGE_VARIANTS[value] ?? "bg-slate-100 text-slate-700 border-slate-200";
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium border ${cls}`}>
      {value}
    </span>
  );
}

export function Card({
  title,
  subtitle,
  actions,
  children,
}: {
  title?: string;
  subtitle?: string;
  actions?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="bg-white rounded-xl border border-slate-200 shadow-xs">
      {(title || actions) && (
        <div className="px-5 py-4 border-b border-slate-100 flex items-center justify-between gap-3">
          <div>
            {title && <h3 className="text-sm font-semibold text-slate-900">{title}</h3>}
            {subtitle && <p className="text-xs text-slate-500 mt-0.5">{subtitle}</p>}
          </div>
          {actions}
        </div>
      )}
      <div className="p-5">{children}</div>
    </div>
  );
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}
