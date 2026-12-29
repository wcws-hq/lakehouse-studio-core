// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Check, Circle, CircleDot, KeyRound, Lock, Minus, SkipForward, type LucideIcon } from "lucide-react";
import { Badge } from "@/components/shell/Badge";
import { cx } from "@/components/shell/cx";
import { STATE_META } from "./model";
import type { StepState } from "./types";

const ICON: Record<StepState, LucideIcon> = {
  not_started: Circle, in_progress: CircleDot, done: Check, needs_input: KeyRound, skipped: SkipForward, not_applicable: Minus, blocked: Lock,
};
const TEXT: Record<StepState, string> = {
  not_started: "text-[var(--faint)]", in_progress: "text-[var(--info)]", done: "text-[var(--ok)]", needs_input: "text-[var(--warn)]",
  skipped: "text-[var(--muted)]", not_applicable: "text-[var(--faint)]", blocked: "text-[var(--accent-2)]",
};

/** The live state of a step as a labelled badge. The label is the text, so the icon is decorative. */
export function StateBadge({ state, className }: { state: StepState; className?: string }) {
  const meta = STATE_META[state];
  const Icon = ICON[state];
  return <Badge tone={meta.tone} icon={<Icon aria-hidden />} className={className}>{meta.label}</Badge>;
}

/** A small round marker for a step in a list: a tick when done, a ring otherwise. The state text goes with it (`label`) for assistive technology. */
export function StateMark({ state, size = 20, className }: { state: StepState; size?: number; className?: string }) {
  const Icon = ICON[state];
  return (
    <span role="img" aria-label={STATE_META[state].label} title={STATE_META[state].label} style={{ width: size, height: size }}
      className={cx("inline-flex shrink-0 items-center justify-center rounded-full border", state === "done" ? "border-[var(--accent-4-line)] bg-[var(--ok-bg)]" : "border-[var(--line-strong)]", TEXT[state], className)}>
      <Icon size={Math.round(size * 0.6)} strokeWidth={state === "done" ? 3 : 2} aria-hidden />
    </span>
  );
}
