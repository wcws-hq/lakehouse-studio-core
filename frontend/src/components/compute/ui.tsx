// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, CircleCheck, CircleX, Copy, User, Users } from "lucide-react";
import { Badge, cx, IconButton, IconTile, Select, Spinner, copyText, type BadgeTone, type Hue } from "@/components/shell";

/* ------------------------------------------------------------------ layout blocks */

/** Titled card. The header row carries optional actions on the right. */
export function Panel({ title, description, actions, children, className, bodyClassName }:
  { title?: ReactNode; description?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; bodyClassName?: string }) {
  return (
    <section className={cx("min-w-0 rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-[var(--divider)] px-4 py-3">
          <div className="min-w-0 flex-1 basis-[200px]">
            <h3 className="truncate text-[14px] font-semibold leading-5">{title}</h3>
            {description && <p className="text-[12px] text-[var(--muted)]">{description}</p>}
          </div>
          {actions}
        </header>
      )}
      <div className={bodyClassName ?? "p-4"}>{children}</div>
    </section>
  );
}

/** Small figure card: a hue-tinted icon, a muted label and a large value. */
export function StatCard({ icon, hue, label, value, hint }: { icon: ReactNode; hue: Hue; label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="flex min-w-0 items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--panel)] px-3.5 py-3 shadow-[var(--shadow-card)]">
      <IconTile icon={icon} hue={hue} size="lg" />
      <div className="min-w-0">
        <div className="truncate text-[12px] text-[var(--muted)]">{label}</div>
        <div className="truncate text-[18px] font-semibold leading-6 tnum">{value}</div>
        {hint && <div className="truncate text-[12px] text-[var(--muted)]">{hint}</div>}
      </div>
    </div>
  );
}

/** Label and value rows separated by hairlines. */
export function Rows({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="divide-y divide-[var(--divider)]">
      {rows.map(([k, v]) => (
        <div key={k} className="flex gap-4 py-2.5 first:pt-0 last:pb-0">
          <dt className="w-40 shrink-0 text-[var(--muted)]">{k}</dt>
          <dd className="min-w-0 flex-1 break-words">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Read-only value in a mono well with a copy button. */
export function CopyField({ label, noun, value, multiline }: { label?: string; noun: string; value: string; multiline?: boolean }) {
  return (
    <div className="min-w-0">
      {label && <div className="mb-1.5 text-[13px] font-medium">{label}</div>}
      <div className="flex items-start gap-1 rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)] py-1 pl-3 pr-1">
        {multiline
          ? <pre className="mono min-w-0 flex-1 overflow-auto whitespace-pre py-1.5 text-[12px] leading-[18px]">{value}</pre>
          : <span className="mono min-w-0 flex-1 truncate py-1.5 text-[12px] leading-[18px]" title={value}>{value}</span>}
        <IconButton label={`Copy ${label ?? noun}`} icon={<Copy />} size="sm" onClick={() => void copyText(value, noun)} className="mt-1" />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ status and people */

const WAREHOUSE_STATE: Record<string, BadgeTone> = { Running: "ok", Stopped: "neutral", Starting: "info", Stopping: "warn" };

/** Warehouse state: Running green, Stopped grey, Starting blue and Stopping amber with a spinner. */
export function WarehouseState({ state }: { state: string }) {
  const busy = state === "Starting" || state === "Stopping";
  const tone = WAREHOUSE_STATE[state] ?? "neutral";
  return <Badge tone={tone} dot={!busy} icon={busy ? <Spinner size={12} className="text-current" /> : undefined}>{state}</Badge>;
}

const ENGINE_STATUS: Record<string, { tone: BadgeTone; label: string }> = {
  ready: { tone: "ok", label: "Running" },
  stopped: { tone: "neutral", label: "Stopped" },
  unreachable: { tone: "err", label: "Unreachable" },
  restoring: { tone: "info", label: "Restoring" },
  unavailable: { tone: "warn", label: "Unavailable" },
  unknown: { tone: "neutral", label: "Not checked" },
};

/** Engine or host status as a tinted badge. `busy` shows a working spinner instead. */
export function EngineStatus({ status, busy, title }: { status: string; busy?: boolean; title?: string }) {
  if (busy) return <span title={title}><Badge tone="info" icon={<Spinner size={12} className="text-current" />}>Working</Badge></span>;
  const s = ENGINE_STATUS[status] ?? ENGINE_STATUS.unknown;
  return <span title={title}><Badge tone={s.tone} dot>{s.label}</Badge></span>;
}

const WAREHOUSE_TYPE: Record<string, "violet" | "cyan" | "neutral"> = { Serverless: "violet", Pro: "cyan", Classic: "neutral" };

export function WarehouseType({ type }: { type: string }) {
  return <Badge tone={WAREHOUSE_TYPE[type] ?? "neutral"}>{type}</Badge>;
}

export function QueryStatus({ status }: { status: string }) {
  return status === "Failed"
    ? <CircleX size={16} className="shrink-0 text-[var(--err)]" role="img" aria-label="Failed" />
    : <CircleCheck size={16} className="shrink-0 text-[var(--ok)]" role="img" aria-label="Finished" />;
}

export function Person({ name, group }: { name: string; group?: boolean }) {
  const Icon = group ? Users : User;
  return <span className="flex w-fit max-w-full items-center gap-1.5 whitespace-nowrap"><Icon size={14} className="shrink-0 text-[var(--muted)]" aria-hidden /><span className="truncate">{name}</span></span>;
}

/* ------------------------------------------------------------------ pagination */

const PAGE_SIZES = [10, 20, 50, 100];

type Paging = { size: number; at: number; pages: number; start: number; setSize: (n: number) => void; setPage: (p: number) => void; reset: () => void };

/** Client-side paging over `total` rows. `at` is clamped when rows disappear. */
export function usePaging(total: number): Paging {
  const [size, setSize] = useState(20);
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(total / size));
  const at = Math.min(page, pages - 1);
  return { size, at, pages, start: at * size, setSize: (n: number) => { setSize(n); setPage(0); }, setPage, reset: () => setPage(0) };
}

/** Range text, previous and next, and a page size menu. Renders nothing while everything fits on one page of the smallest size. */
export function Pagination({ paging, total, noun }: { paging: Paging; total: number; noun: string }) {
  if (total <= PAGE_SIZES[0]) return null;
  const { at, pages, size, start } = paging;
  return (
    <div className="flex items-center justify-end gap-3 pt-3 text-[12px] text-[var(--muted)]">
      <span className="tnum">{start + 1} to {Math.min(total, start + size)} of {total} {noun}</span>
      <Select aria-label="Rows per page" value={String(size)} onChange={(v) => paging.setSize(Number(v))} className="min-w-[104px]"
        options={PAGE_SIZES.map((n) => ({ value: String(n), label: `${n} / page` }))} />
      <IconButton label="Previous page" icon={<ChevronLeft />} disabled={at <= 0} onClick={() => paging.setPage(at - 1)} />
      <IconButton label="Next page" icon={<ChevronRight />} disabled={at + 1 >= pages} onClick={() => paging.setPage(at + 1)} />
    </div>
  );
}
