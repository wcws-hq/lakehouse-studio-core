// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { AlertTriangle, Info } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { Badge, Button, Skeleton, cx, type BadgeTone } from "@/components/shell";
import type { Decision } from "./types";

type Cursored<T> = { items: T[]; next_cursor: string | null };

/** A list read page by page with a cursor: `more()` appends the next page, a new `base` (the URL with its filters) starts over. */
export function useCursorList<T, Extra = Record<string, never>>(base: string | null) {
  const [state, setState] = useState<{ base: string; items: T[]; cursor: string | null; extra: Extra | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const busy = useRef(false);

  useEffect(() => {
    if (!base) return;
    let alive = true;
    api<Cursored<T> & Extra>(base)
      .then((d) => { if (alive) { setState({ base, items: d.items, cursor: d.next_cursor, extra: d }); setError(null); } })
      .catch((e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [base, tick]);

  const current = state && state.base === base ? state : null;
  const more = useCallback(async () => {
    if (!base || !current?.cursor || busy.current) return;
    busy.current = true;
    setLoadingMore(true);
    try {
      const d = await api<Cursored<T>>(`${base}${base.includes("?") ? "&" : "?"}cursor=${encodeURIComponent(current.cursor)}`);
      setState({ base, items: [...current.items, ...d.items], cursor: d.next_cursor, extra: current.extra });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      busy.current = false;
      setLoadingMore(false);
    }
  }, [base, current]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { items: current?.items ?? [], extra: current?.extra ?? null, hasMore: !!current?.cursor, loading: !!base && !current && !error, loadingMore, error, more, reload };
}

export function LoadMore({ hasMore, loading, onMore }: { hasMore: boolean; loading: boolean; onMore: () => void }) {
  if (!hasMore) return null;
  return <div className="flex justify-center py-3"><Button size="sm" loading={loading} disabled={loading} onClick={onMore}>Load more</Button></div>;
}

/** A tinted notice box. `warn` for things that cannot be undone or that are audited, `info` for plain explanations. */
export function Notice({ tone = "info", title, children, className }: { tone?: "info" | "warn"; title?: ReactNode; children: ReactNode; className?: string }) {
  const Icon = tone === "warn" ? AlertTriangle : Info;
  return (
    <div role={tone === "warn" ? "alert" : "note"} className={cx("flex items-start gap-2.5 rounded-lg border px-3 py-2.5 text-[13px]",
      tone === "warn" ? "border-[var(--accent-5-line)] bg-[var(--warn-bg)]" : "border-[var(--accent-line)] bg-[var(--info-bg)]", className)}>
      <Icon size={16} className={cx("mt-0.5 shrink-0", tone === "warn" ? "text-[var(--warn)]" : "text-[var(--accent-text)]")} aria-hidden />
      <div className="min-w-0">
        {title && <div className="font-semibold">{title}</div>}
        <div className="text-[var(--text)]">{children}</div>
      </div>
    </div>
  );
}

/** One number with its label. */
export function Stat({ label, value, note, tone }: { label: string; value: ReactNode; note?: ReactNode; tone?: "warn" | "err" }) {
  return (
    <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3 shadow-[var(--shadow-card)]">
      <div className="text-[12px] font-medium text-[var(--muted)]">{label}</div>
      <div className={cx("tnum mt-1 text-[22px] font-semibold leading-7 tracking-[-0.01em]", tone === "warn" && "text-[var(--warn)]", tone === "err" && "text-[var(--err)]")}>{value}</div>
      {note && <div className="mt-0.5 text-[12px] text-[var(--muted)]">{note}</div>}
    </div>
  );
}

/** A progress bar with a label for screen readers; `percent` is 0 to 100. */
export function Progress({ percent, label, tone }: { percent: number; label: string; tone?: "ok" | "warn" }) {
  const value = Math.max(0, Math.min(100, percent));
  return (
    <div className="h-1.5 overflow-hidden rounded-full bg-[var(--surface-3)]" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value)}>
      <div className="h-full rounded-full transition-[width] duration-500"
        style={{ width: `${value}%`, background: tone === "warn" ? "var(--warn)" : tone === "ok" ? "var(--ok)" : "var(--grad-primary)" }} />
    </div>
  );
}

export function PanelSkeleton({ label, rows = 3 }: { label: string; rows?: number }) {
  return (
    <div role="status" aria-label={label} className="flex flex-col gap-3">
      {Array.from({ length: rows }, (_, i) => <Skeleton key={i} className="h-8 w-full" />)}
    </div>
  );
}

export const DECISION_TONE: Record<Decision, BadgeTone> = { allowed: "ok", warned: "warn", redacted: "info", blocked: "err", refused_model: "err", leak_flagged: "warn" };
export const DECISION_LABEL: Record<Decision, string> = {
  allowed: "Allowed", warned: "Warned", redacted: "Redacted", blocked: "Blocked", refused_model: "Model refused", leak_flagged: "Leak flagged",
};

export function DecisionBadge({ decision }: { decision: Decision }) {
  return <Badge tone={DECISION_TONE[decision]} dot>{DECISION_LABEL[decision] ?? decision}</Badge>;
}

export const fmtInt = (n: number | null | undefined) => (n === null || n === undefined ? "n/a" : n.toLocaleString());
export const fmtMillis = (n: number | null | undefined) => (n === null || n === undefined ? "n/a" : `${n < 10 ? n.toFixed(1) : Math.round(n)} ms`);
export const fmtDateTime = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" }) : "n/a");
export const fmtDays = (n: number | null | undefined) => (n ? `${n.toLocaleString()} ${n === 1 ? "day" : "days"}` : "Kept forever");

const SECOND_MS = 1000;
/** "12 min left" style wording for the time until `iso`; "expired" once it passed. */
export function timeLeft(iso: string, now: number): string {
  const s = Math.floor((new Date(iso).getTime() - now) / SECOND_MS);
  if (s <= 0) return "expired";
  if (s < 60) return `${s} s left`;
  return `${Math.floor(s / 60)} min ${s % 60} s left`;
}

/** The current time, refreshed every `ms`, for countdowns. */
export function useNow(ms: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

/** Collapse an unknown error to its message. */
export const messageOf = (e: unknown) => (e instanceof Error ? e.message : String(e));
