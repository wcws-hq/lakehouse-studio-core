// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { IconTile, Skeleton, cx, type Hue } from "@/components/shell";
import { NOT_RECORDED } from "./UsageModel";

/** One headline figure on a tinted icon tile. A value that is not recorded is muted; `value` null shows a skeleton while loading. */
export function StatCard({ label, value, hint, icon, hue = "blue", className }: { label: string; value: string | null; hint?: ReactNode; icon: ReactNode; hue?: Hue; className?: string }) {
  const unknown = value === NOT_RECORDED || value === "Not recorded";
  return (
    <div className={cx("flex min-w-0 items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4", className)}>
      <IconTile icon={icon} hue={hue} size="lg" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-[12px] font-medium text-[var(--muted)]">{label}</div>
        {value === null ? <Skeleton className="mt-2 h-6 w-20" /> : (
          <div className={cx("mt-0.5 truncate text-[22px] font-semibold leading-7 tracking-[-0.02em] tabular-nums", unknown && "text-[16px] font-medium text-[var(--muted)]")} title={value}>{value}</div>
        )}
        {hint && <div className="mt-0.5 truncate text-[12px] text-[var(--muted)]">{hint}</div>}
      </div>
    </div>
  );
}
