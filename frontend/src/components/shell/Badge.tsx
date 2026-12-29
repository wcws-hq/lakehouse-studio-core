// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { cx } from "./cx";

export type BadgeTone = "neutral" | "info" | "ok" | "warn" | "err";
/** The semantic tones plus two decorative hues for categories that carry no status. */
type Tint = BadgeTone | "violet" | "cyan";

/** Tinted surface, hue text and a hairline in the same hue: readable on every theme (text is at least 4.5:1 on its own tint). */
const TONE: Record<Tint, string> = {
  neutral: "bg-[var(--tag-bg)] text-[var(--text)] shadow-[inset_0_0_0_1px_var(--line)]",
  info: "bg-[var(--info-bg)] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]",
  ok: "bg-[var(--ok-bg)] text-[var(--ok)] shadow-[inset_0_0_0_1px_var(--accent-4-line)]",
  warn: "bg-[var(--warn-bg)] text-[var(--warn)] shadow-[inset_0_0_0_1px_var(--accent-5-line)]",
  err: "bg-[var(--err-bg)] text-[var(--err)] shadow-[inset_0_0_0_1px_var(--accent-6-line)]",
  violet: "bg-[var(--accent-2-bg)] text-[var(--accent-2)] shadow-[inset_0_0_0_1px_var(--accent-2-line)]",
  cyan: "bg-[var(--accent-3-bg)] text-[var(--accent-3)] shadow-[inset_0_0_0_1px_var(--accent-3-line)]",
};
const DOT: Record<Tint, string> = {
  neutral: "bg-[var(--muted)]",
  info: "bg-[var(--info)] shadow-[0_0_8px_var(--info)]",
  ok: "bg-[var(--ok)] shadow-[0_0_8px_var(--ok)]",
  warn: "bg-[var(--warn)] shadow-[0_0_8px_var(--warn)]",
  err: "bg-[var(--err)] shadow-[0_0_8px_var(--err)]",
  violet: "bg-[var(--accent-2)] shadow-[0_0_8px_var(--accent-2)]",
  cyan: "bg-[var(--accent-3)] shadow-[0_0_8px_var(--accent-3)]",
};

/** Compact status or category label: 20px high, 6px radius, tinted by meaning. */
export function Badge({ tone = "neutral", dot, icon, children, className }: { tone?: Tint; dot?: boolean; icon?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <span className={cx("inline-flex h-5 items-center gap-1.5 whitespace-nowrap rounded-md px-2 text-[12px] font-medium leading-4 [&_svg]:size-3", TONE[tone], className)}>
      {dot && <span className={cx("size-1.5 rounded-full", DOT[tone])} />}
      {icon}
      {children}
    </span>
  );
}

/** Colored status dot, 8px, with a faint halo for the semantic tones. */
export function StatusDot({ tone = "neutral", className, title }: { tone?: Tint; className?: string; title?: string }) {
  return <span title={title} className={cx("inline-block size-2 shrink-0 rounded-full", DOT[tone], className)} />;
}

/** Pill-shaped toggle used for quick filters such as "Owned by me". Selected chips get the accent tint and outline. */
export function Chip({ selected, icon, children, onClick, className, disabled }: { selected?: boolean; icon?: ReactNode; children: ReactNode; onClick?: () => void; className?: string; disabled?: boolean }) {
  return (
    <button type="button" aria-pressed={selected} disabled={disabled} onClick={onClick}
      className={cx("inline-flex h-8 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-full border px-3 text-[13px] hover:bg-[var(--hover)] disabled:opacity-50 [&_svg]:size-4",
        selected ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[0_0_16px_-8px_var(--accent)]" : "border-[var(--control-border)] text-[var(--text)] hover:border-[var(--muted)]", className)}>
      {icon}
      {children}
    </button>
  );
}
