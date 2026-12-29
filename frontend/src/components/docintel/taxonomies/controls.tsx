// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId, type ReactNode } from "react";
import { cx } from "@/components/shell";

/** A labelled range input with its value spelled out and an optional explanation. */
export function Slider({ label, hint, value, min, max, step, onChange, format = String, disabled }: {
  label: ReactNode; hint?: ReactNode; value: number; min: number; max: number; step: number; onChange: (v: number) => void; format?: (v: number) => string; disabled?: boolean;
}) {
  const id = useId();
  const hintId = `${id}-hint`;
  return (
    <div className={cx("flex flex-col gap-1", disabled && "opacity-50")}>
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor={id} className="font-medium">{label}</label>
        <output htmlFor={id} className="text-[13px] tabular-nums text-[var(--muted)]">{format(value)}</output>
      </div>
      <input id={id} type="range" min={min} max={max} step={step} value={value} disabled={disabled} aria-describedby={hint ? hintId : undefined}
        onChange={(e) => onChange(Number(e.target.value))} className="h-5 w-full accent-[var(--accent)] disabled:cursor-not-allowed" />
      {hint && <p id={hintId} className="text-[12px] leading-4 text-[var(--muted)]">{hint}</p>}
    </div>
  );
}

type OptionCard<V extends string> = { value: V; title: ReactNode; description: ReactNode };

/** One choice out of a few, each with a plain-language explanation. Native radio inputs, so arrow keys and screen readers work as expected. */
export function OptionCards<V extends string>({ label, value, onChange, options, disabled, columns = "md:grid-cols-3" }: {
  label: string; value: V; onChange: (v: V) => void; options: OptionCard<V>[]; disabled?: boolean; columns?: string;
}) {
  const name = useId();
  return (
    <fieldset className="min-w-0" disabled={disabled}>
      <legend className="mb-1.5 font-medium">{label}</legend>
      <div className={cx("grid grid-cols-1 gap-2", columns)}>
        {options.map((o) => {
          const on = o.value === value;
          return (
            <label key={o.value}
              className={cx("relative flex cursor-pointer flex-col gap-0.5 rounded-lg border p-3 transition-colors has-[:focus-visible]:shadow-[0_0_0_3px_var(--ring)]",
                on ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--line)] bg-[var(--surface-1)] hover:border-[var(--muted)]", disabled && "cursor-not-allowed opacity-60")}>
              <input type="radio" name={name} value={o.value} checked={on} onChange={() => onChange(o.value)} className="sr-only" />
              <span className={cx("font-medium", on && "text-[var(--accent-text)]")}>{o.title}</span>
              <span className="text-[12px] leading-4 text-[var(--muted)]">{o.description}</span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}
