// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Copy } from "lucide-react";
import type { ReactNode } from "react";
import { IconButton, IconTile, Skeleton, StatusDot, copyText, cx, type BadgeTone, type Hue } from "@/components/shell";

/** A bordered panel with an optional tinted icon, a title, an optional one-line note and a right-hand action. `loading` shows placeholder lines instead of the body. */
export function Card({ title, note, action, loading, children, className, icon, hue = "blue" }: { title: string; note?: ReactNode; action?: ReactNode; loading?: boolean; children: ReactNode; className?: string; icon?: ReactNode; hue?: Hue }) {
  return (
    <section aria-label={title} className={cx("min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]", className)}>
      <div className="mb-3 flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-2.5">
          {icon && <IconTile icon={icon} hue={hue} size="md" />}
          <div className="min-w-0">
            <h3 className="text-[14px] font-semibold leading-5 tracking-[-0.01em]">{title}</h3>
            {note && <p className="mt-0.5 text-[12px] leading-4 text-[var(--muted)]">{note}</p>}
          </div>
        </div>
        {action && <div className="shrink-0 text-[12px]">{action}</div>}
      </div>
      {loading ? <div className="flex flex-col gap-2.5" role="status" aria-label={`Loading ${title}`}><Skeleton className="h-4 w-3/4" /><Skeleton className="h-4 w-1/2" /><Skeleton className="h-4 w-2/3" /></div> : children}
    </section>
  );
}

export function CardLink({ href, children }: { href: string; children: ReactNode }) {
  return <Link href={href} className="text-[var(--link)] hover:underline">{children}</Link>;
}

/** A label and a value on one line, for the small facts inside a card. */
export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-[var(--divider)] py-1.5 last:border-b-0">
      <span className="text-[var(--muted)]">{label}</span>
      <span className="min-w-0 text-right tabular-nums">{children}</span>
    </div>
  );
}

export function CopyButton({ text, what, label }: { text: string; what: string; label?: string }) {
  return <IconButton size="sm" label={label ?? `Copy ${what.toLowerCase()}`} icon={<Copy />} onClick={() => void copyText(text, what)} />;
}

export function Muted({ children }: { children: ReactNode }) {
  return <p className="text-[var(--muted)]">{children}</p>;
}

/** Managed service states as a coloured dot and word. */
export const SERVICE_TONE: Record<string, BadgeTone> = { running: "ok", starting: "info", error: "err", unavailable: "warn", stopped: "neutral" };

export function StateLabel({ state }: { state: string }) {
  return (
    <span className="inline-flex items-center gap-2">
      <StatusDot tone={SERVICE_TONE[state] ?? "neutral"} />
      <span className="capitalize">{state}</span>
    </span>
  );
}

/* ---- formatting ---- */

export const NO_DATA = "n/a";

export function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return NO_DATA;
  if (ms >= 60_000) return `${(ms / 60_000).toFixed(1)} min`;
  if (ms >= 1000) return `${(ms / 1000).toFixed(ms >= 10_000 ? 0 : 1)} s`;
  return `${ms >= 100 ? Math.round(ms) : ms.toFixed(1)} ms`;
}

export function fmtPercent(ratio: number): string {
  const p = ratio * 100;
  if (p > 0 && p < 0.1) return "<0.1%";
  return `${p >= 10 ? p.toFixed(0) : p.toFixed(p === 0 ? 0 : 1)}%`;
}

export function fmtUptime(seconds: number): string {
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${Math.floor(seconds % 60)}s`;
  return `${Math.floor(seconds)}s`;
}

export function fmtAge(hours: number | null | undefined): string {
  if (hours === null || hours === undefined) return NO_DATA;
  if (hours < 1) return `${Math.max(1, Math.round(hours * 60))} min ago`;
  if (hours < 48) return `${hours.toFixed(hours < 10 ? 1 : 0)} h ago`;
  return `${Math.round(hours / 24)} days ago`;
}

export function fmtClock(iso: string | number | null | undefined, seconds = true): string {
  if (iso === null || iso === undefined) return NO_DATA;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", ...(seconds ? { second: "2-digit" } : null) });
}

/** A date and time for a row: today shows the time only. */
export function fmtWhen(iso: string | number | null | undefined): string {
  if (iso === null || iso === undefined) return NO_DATA;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toDateString() === new Date().toDateString() ? fmtClock(d.getTime()) : d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
