// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Check, Copy, RefreshCw } from "lucide-react";
import { Badge, Button, EmptyState, Skeleton, cx, copyText, type BadgeTone } from "@/components/shell";

export { Card, Notice, Stat, StatRow, StatRowSkeleton, TrendChart, pct, when, whenShort } from "@/components/quality/shared";
export { fmtAgo, fmtDuration } from "@/components/jobs/ui";
export { cx };

// ---------------------------------------------------------------- formatting

export function fmtBytes(n: number | null | undefined): string {
  if (n == null) return "-";
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}

/** 0..1 as a percentage with `digits` decimals ("93%"); "-" for a missing value. */
export function fmtPct(v: number | null | undefined, digits = 0): string {
  return v == null || Number.isNaN(v) ? "-" : `${(v * 100).toFixed(digits)}%`;
}

export function fmtMs(ms: number | null | undefined): string {
  if (ms == null) return "-";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`;
}

export function fmtCost(usd: number | null | undefined): string {
  if (usd == null) return "-";
  return usd < 0.01 && usd > 0 ? "<$0.01" : `$${usd.toFixed(usd < 1 ? 3 : 2)}`;
}

export function fmtNum(n: number | null | undefined): string {
  return n == null ? "-" : n.toLocaleString();
}

type Money = { amount: number; currency: string | null };

/** The extractor stores a currency value as `{amount, currency}`. */
export function isMoney(v: unknown): v is Money {
  if (typeof v !== "object" || v === null || Array.isArray(v)) return false;
  const m = v as Record<string, unknown>;
  return typeof m.amount === "number" && (m.currency === null || m.currency === undefined || typeof m.currency === "string") && Object.keys(m).every((k) => k === "amount" || k === "currency");
}

/** A currency value for reading: "1,344.70 EUR". */
export function moneyText(m: Money): string {
  const amount = m.amount.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 6 });
  return m.currency ? `${amount} ${m.currency}` : amount;
}

/** A currency value for editing: "1344.7 EUR", the same number a person would type. */
export function moneyInput(m: Money): string {
  return m.currency ? `${m.amount} ${m.currency}` : String(m.amount);
}

/** What was typed for a currency field: "1344.70 EUR" gives `{amount, currency}` so the code is kept, a bare number gives the number (the field's default currency applies). Null when it is neither. */
export function parseMoney(text: string): Money | number | null {
  const m = /^\s*(-?[\d.,\s]+?)\s*([A-Za-z]{3})?\s*$/.exec(text);
  if (!m) return null;
  const n = Number(m[1].replace(/[\s,]/g, ""));
  if (!Number.isFinite(n)) return null;
  return m[2] ? { amount: n, currency: m[2].toUpperCase() } : n;
}

/** The last path segment of a label ("finance/invoice" shows "invoice"). */
export function leafLabel(label: string): string {
  return label.split("/").pop() ?? label;
}

/** "2026-10-15T09:16:00+00:00" to a Date, or null for an empty or invalid value. */
export function parseTime(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

// ---------------------------------------------------------------- confidence

/** Calibrated confidence bands used everywhere: at least 0.85 is high, at least 0.6 medium, below that low. docs/docintel.md explains them. */
export const CONFIDENCE_HIGH = 0.85;
export const CONFIDENCE_MEDIUM = 0.6;

export function confidenceTone(v: number | null | undefined): "ok" | "warn" | "err" | "neutral" {
  if (v == null) return "neutral";
  return v >= CONFIDENCE_HIGH ? "ok" : v >= CONFIDENCE_MEDIUM ? "warn" : "err";
}

const TONE_VAR = { ok: "var(--ok)", warn: "var(--warn)", err: "var(--err)", neutral: "var(--faint)" } as const;

/** A thin bar with the percentage next to it. `compact` drops the bar for dense tables (colored number only). */
export function ConfidenceBar({ value, compact, label = "Confidence", className }: { value: number | null | undefined; compact?: boolean; label?: string; className?: string }) {
  const tone = confidenceTone(value);
  if (value == null) return <span className="text-[var(--faint)]">-</span>;
  const text = `${Math.round(value * 100)}%`;
  if (compact) return <span className="tabular-nums font-medium" style={{ color: TONE_VAR[tone] }} title={`${label} ${text}`}>{text}</span>;
  return (
    <span className={cx("inline-flex min-w-0 items-center gap-2", className)} role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)}>
      <span className="h-1.5 w-16 shrink-0 overflow-hidden rounded-full bg-[var(--surface-4)]">
        <span className="block h-full rounded-full" style={{ width: `${Math.max(2, value * 100)}%`, background: TONE_VAR[tone] }} />
      </span>
      <span className="w-9 shrink-0 text-right text-[12px] tabular-nums" style={{ color: TONE_VAR[tone] }}>{text}</span>
    </span>
  );
}

// ---------------------------------------------------------------- statuses

type StatusLook = { label: string; tone: BadgeTone };
const STATUS: Record<string, StatusLook> = {
  // documents
  stored: { label: "Stored", tone: "neutral" }, parsing: { label: "Parsing", tone: "info" }, parsed: { label: "Parsed", tone: "ok" }, purged: { label: "Purged", tone: "neutral" },
  // runs, batches, evaluation runs
  queued: { label: "Queued", tone: "neutral" }, running: { label: "Running", tone: "info" }, succeeded: { label: "Succeeded", tone: "ok" }, failed: { label: "Failed", tone: "err" },
  cancelled: { label: "Canceled", tone: "neutral" }, cancelling: { label: "Canceling", tone: "warn" }, needs_review: { label: "Needs review", tone: "warn" },
  paused: { label: "Paused", tone: "warn" }, interrupted: { label: "Interrupted", tone: "warn" }, pending: { label: "Pending", tone: "neutral" }, skipped: { label: "Skipped", tone: "neutral" },
  // review items
  open: { label: "Open", tone: "info" }, in_review: { label: "In review", tone: "info" }, accepted: { label: "Accepted", tone: "ok" }, corrected: { label: "Corrected", tone: "ok" },
  rejected: { label: "Rejected", tone: "err" }, escalated: { label: "Escalated", tone: "warn" }, closed: { label: "Closed", tone: "neutral" },
  // decision outcomes
  approved: { label: "Auto-approved", tone: "ok" }, review: { label: "Review", tone: "warn" }, routed: { label: "Routed", tone: "info" }, none: { label: "No decision", tone: "neutral" },
  // extracted fields
  found: { label: "Found", tone: "ok" }, missing: { label: "Missing", tone: "err" }, ambiguous: { label: "Ambiguous", tone: "warn" },
  // priorities
  low: { label: "Low", tone: "neutral" }, normal: { label: "Normal", tone: "info" }, high: { label: "High", tone: "warn" }, urgent: { label: "Urgent", tone: "err" },
};

/** A badge for any status value of the module (document, run, batch, review item, decision outcome, field, priority). Unknown values show as written. */
export function StatusChip({ status, label }: { status: string | null | undefined; label?: string }) {
  if (!status) return <span className="text-[var(--faint)]">-</span>;
  const s = STATUS[status] ?? { label: status.replace(/_/g, " "), tone: "neutral" as const };
  return <Badge tone={s.tone} dot={s.tone !== "neutral"}>{label ?? s.label}</Badge>;
}

export function statusLabel(status: string): string {
  return STATUS[status]?.label ?? status.replace(/_/g, " ");
}

// ---------------------------------------------------------------- states

/** Failed load: the message, a Retry button. Used in place of a list or a pane. */
export function LoadError({ title = "Could not load this", message, onRetry, compact }: { title?: string; message: string; onRetry?: () => void; compact?: boolean }) {
  return (
    <EmptyState compact={compact} art="data" title={title} description={message}
      action={onRetry ? <Button icon={<RefreshCw />} onClick={onRetry}>Retry</Button> : undefined} />
  );
}

/** What a person without the Read Document Intelligence permission sees in place of a project list or a project: said plainly, with nothing to retry. */
export function NoDocAccess() {
  return (
    <EmptyState art="folder" title="You do not have access to Document Intelligence"
      description="Document Intelligence needs the Read Document Intelligence permission. Ask a workspace admin if you need it." />
  );
}

/** Skeleton lines for a pane that is loading. */
export function PaneSkeleton({ rows = 5, className }: { rows?: number; className?: string }) {
  return (
    <div role="status" aria-label="Loading" className={cx("flex flex-col gap-2.5", className)}>
      {Array.from({ length: rows }, (_, i) => <Skeleton key={i} className="h-4" style={{ width: `${88 - ((i * 13) % 40)}%` }} />)}
    </div>
  );
}

/** Keyboard key cap, for the shortcut hints of the viewer and the review mode. */
export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="inline-flex h-5 min-w-5 items-center justify-center rounded border border-[var(--control-border)] bg-[var(--surface-3)] px-1 font-mono text-[11px] leading-none text-[var(--muted)]">{children}</kbd>;
}

/** An id or hash in monospace with a copy button. */
export function CopyId({ value, label = "ID", short = 0 }: { value: string; label?: string; short?: number }) {
  const [done, setDone] = useState(false);
  const shown = short > 0 && value.length > short ? value.slice(0, short) : value;
  return (
    <button type="button" title={`Copy ${label}`} aria-label={`Copy ${label} ${value}`} className="group inline-flex max-w-full cursor-pointer items-center gap-1 rounded font-mono text-[12px] text-[var(--muted)] hover:text-[var(--text)]"
      onClick={() => { void copyText(value, label); setDone(true); setTimeout(() => setDone(false), 1200); }}>
      <span className="truncate">{shown}</span>
      {done ? <Check size={12} className="shrink-0 text-[var(--ok)]" /> : <Copy size={12} className="shrink-0 opacity-0 group-hover:opacity-70 group-focus-visible:opacity-70" />}
    </button>
  );
}

/** Pretty printed JSON in a scrollable monospace block. */
export function JsonBlock({ value, maxHeight = 360, className }: { value: unknown; maxHeight?: number; className?: string }) {
  return (
    <pre className={cx("overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 font-mono text-[12px] leading-5", className)} style={{ maxHeight }}>
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

/** Label and value pairs in two columns (provenance, run versions). */
export function KeyValueList({ rows }: { rows: [ReactNode, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[minmax(110px,max-content)_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-[13px]">
      {rows.map(([k, v], i) => (
        <div key={i} className="contents">
          <dt className="text-[var(--muted)]">{k}</dt>
          <dd className="min-w-0 break-words">{v ?? "-"}</dd>
        </div>
      ))}
    </dl>
  );
}
