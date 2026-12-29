// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Skeleton } from "@/components/shell";
import { fmtAmount, fmtLimit, type Unit } from "./types";

/** One quota: what is used, the limit, and a bar that turns amber at 80% and red at the limit. Without a limit it only reports the use. */
export default function UsageBar({ label, unit, used, limit, note }: { label: string; unit: Unit; used: number | null; limit: number | null; note?: string }) {
  const ratio = used !== null && limit ? used / limit : null;
  const fill = ratio === null ? "var(--grad-primary)" : ratio >= 1 ? "var(--err)" : ratio >= 0.8 ? "var(--warn)" : "var(--grad-primary)";
  const glow = ratio === null ? "var(--accent)" : ratio >= 1 ? "var(--err)" : ratio >= 0.8 ? "var(--warn)" : "var(--accent)";
  const usedText = used === null ? "Measuring" : unit === "count" ? `${Math.round(used)} running` : fmtAmount(unit, used);
  return (
    <div className="min-w-0">
      <div className="flex items-baseline justify-between gap-3">
        <span className="font-semibold">{label}</span>
        <span className="tnum text-[var(--muted)]">
          <span className="text-[var(--text)]">{usedText}</span>
          {limit !== null && <> of {unit === "count" ? fmtLimit(unit, limit) : fmtAmount(unit, limit)}</>}
        </span>
      </div>
      <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-[var(--surface-3)]"
        role={ratio === null ? undefined : "progressbar"} aria-label={`${label} used`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={ratio === null ? undefined : Math.min(100, Math.round(ratio * 100))}>
        {ratio !== null && <div className="h-full rounded-full transition-[width] duration-500" style={{ width: `${Math.min(100, Math.max(ratio > 0 ? 2 : 0, ratio * 100))}%`, background: fill, boxShadow: `0 0 10px -2px ${glow}` }} />}
      </div>
      <div className="mt-1.5 min-h-4 text-[12px] text-[var(--muted)]">{limit === null ? note ?? "No limit set" : note ?? `${Math.min(999, Math.round((ratio ?? 0) * 100))}% used`}</div>
    </div>
  );
}

/** Placeholder grid shaped like the usage bars while a tab loads. */
export function UsageSkeleton({ label }: { label: string }) {
  return (
    <div role="status" aria-label={label} className="grid gap-x-8 gap-y-6 md:grid-cols-2">
      {Array.from({ length: 6 }, (_, i) => (
        <div key={i} className="grid gap-2.5">
          <div className="flex justify-between"><Skeleton className="h-3.5 w-32" /><Skeleton className="h-3.5 w-24" /></div>
          <Skeleton className="h-1.5 w-full rounded-full" />
          <Skeleton className="h-3 w-20" />
        </div>
      ))}
    </div>
  );
}
