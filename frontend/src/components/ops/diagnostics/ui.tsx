// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import type { ReactNode } from "react";
import { Badge, Chip, EmptyState, Tooltip, cx, type BadgeTone } from "@/components/shell";
import { ErrorBanner, Pager, fmtTime } from "@/components/admin/ui";
import { CopyButton } from "@/components/ops/dashboard/ui";
import { relativeTime } from "@/components/rbac/time";
import type { ApiError } from "@/app/lib";
import { PAGE_SIZE, traceHref } from "./api";
import type { IssueStatus, IssueType } from "./types";

const STATUS_TONE: Record<IssueStatus, BadgeTone> = { new: "info", ongoing: "warn", regressed: "err", resolved: "ok", ignored: "neutral" };
export const STATUS_ORDER: IssueStatus[] = ["new", "regressed", "ongoing", "resolved", "ignored"];
export const TYPE_ORDER: IssueType[] = ["client", "server", "background"];

export function StatusBadge({ status }: { status: IssueStatus }) {
  return <Badge tone={STATUS_TONE[status]} dot className="capitalize">{status}</Badge>;
}

export function TypeBadge({ type }: { type: IssueType }) {
  return <Badge tone={type === "client" ? "cyan" : type === "server" ? "violet" : "neutral"} className="capitalize">{type}</Badge>;
}

/** A time as "3 hours ago" with the exact local time on hover. */
export function When({ iso, className }: { iso: string | null | undefined; className?: string }) {
  if (!iso) return <span className="text-[var(--muted)]">never</span>;
  return <time dateTime={iso} title={fmtTime(iso)} className={cx("whitespace-nowrap", className)}>{relativeTime(iso)}</time>;
}

/** The HTTP status in the colour of its class. */
export function StatusCode({ status }: { status: number | null | undefined }) {
  if (status === null || status === undefined) return <span className="text-[var(--muted)]">n/a</span>;
  const tone = status >= 500 ? "text-[var(--err)]" : status >= 400 ? "text-[var(--warn)]" : "text-[var(--ok)]";
  return <span className={cx("tnum font-medium", tone)}>{status}</span>;
}

/** A trace or request id in mono type: it links to the Trace tab and can be copied. */
export function TraceId({ id, className }: { id: string | null | undefined; className?: string }) {
  if (!id) return <span className="text-[var(--muted)]">none</span>;
  return (
    <span className={cx("inline-flex max-w-full items-center gap-1", className)}>
      <Link href={traceHref(id)} title={`Look up trace ${id}`} className="mono truncate text-[12px] text-[var(--link)] hover:underline">{id.length > 12 ? `${id.slice(0, 8)}...` : id}</Link>
      <CopyButton text={id} what="Trace ID" label="Copy trace ID" />
    </span>
  );
}

/** Hourly counts as a small area-less line. The figure is announced for screen readers; the drawing is decoration. */
export function Sparkline({ values, className }: { values: number[]; className?: string }) {
  const total = values.reduce((a, b) => a + b, 0);
  const label = `${total.toLocaleString()} events in the last ${values.length} hours`;
  const w = 88;
  const h = 22;
  const max = Math.max(1, ...values);
  const step = values.length > 1 ? w / (values.length - 1) : w;
  const pts = values.map((v, i) => `${(i * step).toFixed(1)},${(h - 2 - (v / max) * (h - 4)).toFixed(1)}`).join(" ");
  return (
    <svg role="img" aria-label={label} viewBox={`0 0 ${w} ${h}`} className={cx("h-[22px] w-[88px] shrink-0 text-[var(--accent)]", className)}>
      <title>{label}</title>
      {values.length > 0 && <polyline points={pts} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" />}
    </svg>
  );
}

/** A named block of a detail page. */
export function Section({ title, note, action, children, className }: { title: string; note?: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section aria-label={title} className={cx("min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]", className)}>
      <div className="flex items-start justify-between gap-3 border-b border-[var(--divider)] px-4 py-2.5">
        <div className="min-w-0">
          <h3 className="text-[14px] font-semibold leading-5">{title}</h3>
          {note && <p className="text-[12px] leading-4 text-[var(--muted)]">{note}</p>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
      <div className="p-4">{children}</div>
    </section>
  );
}

/** A failed read in place: the server's message with a retry, or the no-access state for a 403. */
export function LoadError({ error, onRetry, what }: { error: ApiError | { message: string; status?: number }; onRetry: () => void; what: string }) {
  if (error.status === 403) return <EmptyState compact title="You do not have access to this" description={`Reading ${what} needs a diagnostics permission your role does not hold.`} />;
  return <ErrorBanner onRetry={onRetry}>Could not load {what}: {error.message}</ErrorBanner>;
}

/** Wraps a table's page controls: the offset and limit of the answer become the page number. */
export function ListPager({ total, offset, onOffset, label, limit = PAGE_SIZE }: { total: number; offset: number; onOffset: (o: number) => void; label: string; limit?: number }) {
  if (total <= limit) return total > 0 ? <p className="py-3 text-right text-[13px] text-[var(--muted)] tnum">{total.toLocaleString()} {label}</p> : null;
  return <Pager page={Math.floor(offset / limit)} pages={Math.ceil(total / limit)} total={total} label={label} onPage={(p) => onOffset(p * limit)} />;
}

/** A row of labelled controls above a table; wraps on narrow screens. */
export function FilterBar({ children }: { children: ReactNode }) {
  return <div className="mb-3 flex flex-wrap items-center gap-2">{children}</div>;
}

/** A toggle chip with a count, for status and type filters. */
export function CountChip({ label, count, selected, onClick }: { label: string; count?: number; selected: boolean; onClick: () => void }) {
  return <Chip selected={selected} onClick={onClick} className="capitalize">{label}{count !== undefined && <span className="tnum text-[12px] opacity-70">{count.toLocaleString()}</span>}</Chip>;
}

/** The control is shown but off when the caller lacks manage; the reason is the tooltip. */
export function GatedButton({ allowed, hint, children }: { allowed: boolean; hint: string; children: ReactNode }) {
  return allowed ? <>{children}</> : <Tooltip label={hint}><span className="inline-flex">{children}</span></Tooltip>;
}
