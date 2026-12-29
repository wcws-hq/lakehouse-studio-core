// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check, Minus } from "lucide-react";
import { cx } from "@/components/shell";
import { STEPS, type StepId, type StepState } from "./types";

/**
 * Progress through the wizard as a numbered list. Every step is a real button (Tab and Enter work), the current one carries
 * aria-current="step" and each button says in words whether it is done or skipped. Steps are reachable in any order once the owner exists.
 */
export function Stepper({ current, status, ownerExists, onSelect }: {
  current: StepId; status: Partial<Record<StepId, StepState>>; ownerExists: boolean; onSelect: (id: StepId) => void;
}) {
  return (
    <nav aria-label="Setup progress">
      <ol className="flex items-center">
        {STEPS.map((s, i) => {
          const active = s.id === current;
          const state = status[s.id];
          const locked = s.id === "owner" ? ownerExists || !active : !ownerExists;
          const note = active ? "current step" : state === "done" ? "done" : state === "skipped" ? "skipped" : "not started";
          return (
            <li key={s.id} className={cx("flex items-center", i < STEPS.length - 1 && "min-w-0 flex-1")}>
              <button type="button" aria-current={active ? "step" : undefined} disabled={locked && !active} title={s.label}
                aria-label={`Step ${i + 1}: ${s.label}, ${note}`} onClick={() => onSelect(s.id)}
                className="group flex size-10 shrink-0 cursor-pointer items-center justify-center rounded-full outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)] disabled:cursor-not-allowed disabled:opacity-60">
                <span className={cx("flex size-7 items-center justify-center rounded-full border text-[12px] font-semibold transition-colors",
                  active ? "border-[var(--brand-accent,var(--accent))] bg-[var(--surface-3)] text-[var(--text)] shadow-[0_0_0_3px_var(--ring)]"
                    : state === "done" ? "border-[var(--accent-4-line)] bg-[var(--ok-bg)] text-[var(--ok)]"
                    : state === "skipped" ? "border-dashed border-[var(--control-border)] text-[var(--muted)]"
                    : "border-[var(--control-border)] text-[var(--muted)] group-enabled:group-hover:border-[var(--muted)]")}>
                  {state === "done" && !active ? <Check size={14} strokeWidth={3} aria-hidden /> : state === "skipped" && !active ? <Minus size={14} aria-hidden /> : i + 1}
                </span>
              </button>
              {i < STEPS.length - 1 && <span aria-hidden className={cx("mx-0.5 h-px min-w-1 flex-1", state === "done" ? "bg-[var(--ok)] opacity-60" : "bg-[var(--line-strong)]")} />}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
