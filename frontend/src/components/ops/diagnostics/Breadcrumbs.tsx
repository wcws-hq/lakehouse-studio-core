// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Compass, Flag, Keyboard, MessageSquare, MousePointerClick, PanelTop, Terminal, Webhook, type LucideIcon } from "lucide-react";
import { fmtMs } from "@/components/ops/dashboard/ui";
import type { Breadcrumb, BreadcrumbType } from "./types";
import { StatusCode, TraceId } from "./ui";

const ICON: Record<BreadcrumbType, LucideIcon> = { nav: Compass, click: MousePointerClick, key: Keyboard, api: Webhook, toast: MessageSquare, dialog: PanelTop, flag: Flag, console: Terminal };
const LABEL: Record<BreadcrumbType, string> = { nav: "Navigation", click: "Click", key: "Key", api: "API call", toast: "Toast", dialog: "Dialog", flag: "Flag", console: "Console" };

/** Seconds before the end of the trail: "-12.4 s", and "0 s" for the last step. */
function offset(ms: number): string {
  if (ms <= 0) return "0 s";
  return ms >= 60_000 ? `-${(ms / 60_000).toFixed(1)} min` : `-${(ms / 1000).toFixed(ms >= 10_000 ? 0 : 1)} s`;
}

/**
 * The steps that led up to an error, oldest first, as a vertical list. Each step shows how long before the error it happened
 * (`endsAt` is the error time in epoch ms; without it the last step counts as zero). API steps show their status and a copyable trace ID.
 */
export function BreadcrumbTimeline({ items, endsAt }: { items: Breadcrumb[]; endsAt?: number }) {
  if (items.length === 0) return <p className="text-[var(--muted)]">No breadcrumbs were captured. They are only kept for browser errors while breadcrumb capture is on.</p>;
  const end = endsAt ?? Math.max(...items.map((b) => b.ts));
  return (
    <ol aria-label="Steps before the error" className="relative space-y-0 border-l border-[var(--line)] pl-4">
      {items.map((b, i) => {
        const Icon = ICON[b.type] ?? Compass;
        return (
          <li key={`${b.ts}-${i}`} className="relative py-1.5">
            <span aria-hidden className="absolute -left-[25px] top-2 flex size-4 items-center justify-center rounded-full border border-[var(--line)] bg-[var(--surface-2)] text-[var(--muted)]"><Icon size={10} /></span>
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-[13px]">
              <span className="mono w-16 shrink-0 text-right text-[12px] text-[var(--muted)] tnum" title={new Date(b.ts).toLocaleString()}>{offset(end - b.ts)}</span>
              <span className="text-[12px] text-[var(--muted)]">{LABEL[b.type] ?? b.type}</span>
              <span className="min-w-0 break-words">{b.message}</span>
              {b.data && (b.data.route || b.data.status !== undefined) && (
                <span className="inline-flex flex-wrap items-center gap-x-2 text-[12px]">
                  {b.data.method && <span className="mono">{b.data.method}</span>}
                  {b.data.route && <span className="mono text-[var(--muted)]">{b.data.route}</span>}
                  {b.data.status !== undefined && <StatusCode status={b.data.status} />}
                  {b.data.duration_ms !== undefined && <span className="tnum text-[var(--muted)]">{fmtMs(b.data.duration_ms)}</span>}
                  {b.data.trace_id && <TraceId id={b.data.trace_id} />}
                </span>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
