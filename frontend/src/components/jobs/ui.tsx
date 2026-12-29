// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Ban, CheckCircle2, CircleDashed, Loader, SkipForward, TriangleAlert, XCircle } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { Badge, Skeleton, cx, type BadgeTone } from "@/components/shell";

export { cx };

/** Radio-style button group on a recessed track: the selected option is lifted and tinted in the accent hue. */
export function Segmented<T extends string>({ options, value, onChange, label }: { options: { value: T; label: string }[]; value: T; onChange: (v: T) => void; label?: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex h-8 items-center gap-0.5 rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)] p-0.5">
      {options.map((o) => {
        const on = o.value === value;
        return (
          <button key={o.value} type="button" role="radio" aria-checked={on} onClick={() => onChange(o.value)}
            className={cx("h-full cursor-pointer whitespace-nowrap rounded-md px-3 text-[13px] font-medium transition-colors",
              on ? "bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line),0_0_14px_-8px_var(--accent)]" : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

/** How a run or task status reads: its label, the semantic tone it is tinted in, and the CSS color of that tone (bars, dots, graph edges). */
export const STATUS: Record<string, { label: string; tone: BadgeTone; color: string }> = {
  success: { label: "Succeeded", tone: "ok", color: "var(--ok)" },
  pass: { label: "Pass", tone: "ok", color: "var(--ok)" },
  failed: { label: "Failed", tone: "err", color: "var(--err)" },
  error: { label: "Error", tone: "err", color: "var(--err)" },
  fail: { label: "Fail", tone: "err", color: "var(--err)" },
  "runtime error": { label: "Error", tone: "err", color: "var(--err)" },
  warn: { label: "Warning", tone: "warn", color: "var(--warn)" },
  running: { label: "Running", tone: "info", color: "var(--accent)" },
  pending: { label: "Pending", tone: "neutral", color: "var(--muted)" },
  cancelled: { label: "Canceled", tone: "neutral", color: "var(--muted)" },
  skipped: { label: "Skipped", tone: "neutral", color: "var(--muted)" },
  excluded: { label: "Excluded", tone: "neutral", color: "var(--muted)" },
};

export const statusOf = (status: string) => STATUS[status] ?? { label: status, tone: "neutral" as const, color: "var(--muted)" };

function StatusIcon({ status }: { status: string }) {
  const p = { "aria-hidden": true, className: cx("shrink-0", status === "running" && "animate-spin") };
  switch (status) {
    case "success": case "pass": return <CheckCircle2 {...p} />;
    case "failed": case "error": case "fail": case "runtime error": return <XCircle {...p} />;
    case "warn": return <TriangleAlert {...p} />;
    case "running": return <Loader {...p} />;
    case "cancelled": return <Ban {...p} />;
    case "skipped": case "excluded": return <SkipForward {...p} />;
    default: return <CircleDashed {...p} />;
  }
}

/** Status icon plus label on a tint of the status color, as shown in run tables and headers. */
export function StatusBadge({ status }: { status: string }) {
  const s = statusOf(status);
  return <Badge tone={s.tone} icon={<StatusIcon status={status} />}>{s.label}</Badge>;
}

/** Placeholder for a job or run page while it loads: title row, tabs and two content blocks. */
export function DetailSkeleton() {
  return (
    <div className="p-4" role="status" aria-label="Loading">
      <Skeleton className="mb-3 h-3 w-40" />
      <div className="mb-5 flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><Skeleton className="h-6 w-72" /></div>
      <Skeleton className="mb-4 h-5 w-48" />
      <div className="grid grid-cols-[minmax(0,1fr)_455px] gap-4 max-xl:grid-cols-1">
        <Skeleton className="h-[360px] rounded-xl" />
        <Skeleton className="h-[360px] rounded-xl" />
      </div>
    </div>
  );
}

export function fmtDuration(ms: number | null | undefined): string {
  if (ms == null || ms < 0) return "-";
  if (ms < 1000) return `${ms}ms`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h}h ${m % 60}m` : `${Math.floor(h / 24)}d ${h % 24}h`;
}

export function fmtTime(ms: number | null | undefined): string {
  if (!ms) return "-";
  return new Date(ms).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
}

export function fmtAgo(ms: number | null | undefined): string {
  if (!ms) return "-";
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/**
 * A list that pages with `X-Next-Page-Token` (a bare JSON array) and reads on: the first page is fetched like `useFetch` does (and re-fetched every `intervalMs`),
 * `loadMore` appends the next page. `path` carries `page_size` and every filter; the rows already loaded stay when the first page is refreshed. A change of `path` starts over.
 */
export function usePagedFetch<T extends { id: number | string }>(path: string, intervalMs = 0) {
  type State = { path: string; head: T[] | null; extra: T[]; tail: string | null };
  const [state, setState] = useState<State>({ path, head: null, extra: [], tail: null });
  const [error, setError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [tick, setTick] = useState(0);
  const cur: State = state.path === path ? state : { path, head: null, extra: [], tail: null }; // a changed path (another filter) starts over
  useEffect(() => {
    let alive = true;
    let busy = false;
    const load = () => {
      if (busy) return;
      busy = true;
      let token: string | null = null;
      api<T[]>(path, { onHeaders: (h) => { token = h.get("x-next-page-token"); } })
        .then((d) => { if (alive) { setState((s) => (s.path === path ? { ...s, head: d, tail: s.extra.length ? s.tail : token } : { path, head: d, extra: [], tail: token })); setError(null); } })
        .catch((e: Error) => { if (alive) setError(e.message); })
        .finally(() => { busy = false; });
    };
    const poll = () => { if (!document.hidden) load(); };
    load();
    const id = intervalMs ? setInterval(poll, intervalMs) : undefined;
    if (intervalMs) document.addEventListener("visibilitychange", poll);
    return () => { alive = false; clearInterval(id); document.removeEventListener("visibilitychange", poll); };
  }, [path, intervalMs, tick]);
  const tail = cur.tail;
  const loadMore = useCallback(async () => {
    if (!tail) return;
    setLoadingMore(true);
    let token: string | null = null;
    try {
      const d = await api<T[]>(`${path}&page_token=${encodeURIComponent(tail)}`, { onHeaders: (h) => { token = h.get("x-next-page-token"); } });
      setState((s) => (s.path === path ? { ...s, extra: [...s.extra, ...d], tail: token } : s));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoadingMore(false);
    }
  }, [path, tail]);
  const data = useMemo(() => {
    if (!cur.head) return null;
    const seen = new Set(cur.head.map((r) => r.id));
    return [...cur.head, ...cur.extra.filter((r) => !seen.has(r.id))];
  }, [cur.head, cur.extra]);
  const reload = useCallback(() => { setState((s) => ({ ...s, extra: [], tail: null })); setTick((t) => t + 1); }, []);
  return { data, error, reload, hasMore: tail !== null, loadMore, loadingMore };
}

/**
 * Fetch a JSON endpoint, optionally re-fetching every `intervalMs` (0 disables polling, null path disables fetching). `erased` is true when the item answered 410 (crypto-erased AI content).
 * Polling pauses while the browser tab is hidden and reads again as soon as it is shown; a read still on its way is waited for instead of stacked.
 */
export function useFetch<T>(path: string | null, intervalMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [erased, setErased] = useState(false);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    let busy = false;
    const load = () => {
      if (busy) return;
      busy = true;
      api<T>(path).then((d) => { if (alive) { setData(d); setError(null); setErased(false); } }).catch((e: Error) => { if (alive) { setError(e.message); setErased(e instanceof ApiError && e.status === 410); } }).finally(() => { busy = false; });
    };
    const poll = () => { if (!document.hidden) load(); };
    load();
    const id = intervalMs ? setInterval(poll, intervalMs) : undefined;
    if (intervalMs) document.addEventListener("visibilitychange", poll);
    return () => { alive = false; clearInterval(id); document.removeEventListener("visibilitychange", poll); };
  }, [path, intervalMs, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, erased, reload };
}
