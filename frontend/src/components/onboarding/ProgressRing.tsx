// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { cx } from "@/components/shell/cx";

/**
 * A circular progress indicator. `value` is 0 to 100. The label sits in the middle (a percentage by default).
 * It is decorative next to text that already says the numbers, unless `label` is passed for assistive technology.
 */
export function ProgressRing({ value, size = 44, stroke = 4, tone = "accent", children, label, className }:
  { value: number; size?: number; stroke?: number; tone?: "accent" | "ok" | "warn" | "err"; children?: ReactNode; label?: string; className?: string }) {
  const pct = Math.max(0, Math.min(100, Math.round(value)));
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const color = tone === "ok" ? "var(--ok)" : tone === "warn" ? "var(--warn)" : tone === "err" ? "var(--err)" : "var(--accent)";
  return (
    <span role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true}
      className={cx("relative inline-flex shrink-0 items-center justify-center", className)} style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--line-strong)" strokeWidth={stroke} />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={color} strokeWidth={stroke} strokeLinecap="round"
          strokeDasharray={c} strokeDashoffset={c * (1 - pct / 100)} style={{ transition: "stroke-dashoffset 400ms var(--ease)" }} />
      </svg>
      <span className="absolute inset-0 flex items-center justify-center text-[11px] font-semibold tabular-nums leading-none">{children ?? `${pct}%`}</span>
    </span>
  );
}

/** Colour of a readiness score: red below 50, amber below 80, green from 80. */
export function scoreTone(score: number): "ok" | "warn" | "err" {
  return score >= 80 ? "ok" : score >= 50 ? "warn" : "err";
}
