// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { CircleAlert, X } from "lucide-react";
import { Button, IconButton } from "@/components/shell";

/** Inline error callout in the error tint. `onRetry` and `onDismiss` add the matching actions. */
export function ErrorBanner({ message, onRetry, onDismiss }: { message: ReactNode; onRetry?: () => void; onDismiss?: () => void }) {
  if (!message) return null;
  return (
    <div role="alert" className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2.5 text-[13px]">
      <CircleAlert size={16} className="mt-0.5 shrink-0 text-[var(--err)]" />
      <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">{message}</span>
      {onRetry && <Button size="sm" onClick={onRetry}>Retry</Button>}
      {onDismiss && <IconButton label="Dismiss" icon={<X />} size="sm" tooltip={false} onClick={onDismiss} />}
    </div>
  );
}

const DATE_FMT = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });

export function formatDate(ms: number | null | undefined): string {
  return ms == null ? "" : DATE_FMT.format(new Date(ms));
}

export function timeAgo(ms: number | null | undefined): string {
  if (ms == null) return "";
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return "just now";
  const units: [number, string][] = [[60, "minute"], [3600, "hour"], [86400, "day"], [86400 * 30, "month"], [86400 * 365, "year"]];
  let label = "minute", div = 60;
  for (const [d, l] of units) if (s >= d) { div = d; label = l; }
  const n = Math.floor(s / div);
  return `${n} ${label}${n === 1 ? "" : "s"} ago`;
}

/** Local date and time as YYYY-MM-DD HH:MM:SS, used in default item names. */
export function localStamp(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/** A byte count as people read it: 812 B, 3.4 KB, 12 MB. */
export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB"];
  let v = n / 1024, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || Number.isInteger(v) ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

export function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
