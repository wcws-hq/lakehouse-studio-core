// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId, useState, type ReactNode } from "react";
import { Check, Toggle } from "@/components/admin/ui";
import { Input, cx } from "@/components/shell";

/** A titled card of related controls in the template editor. `summary` is the one-line live sentence of what the section's current setting does. */
export function Panel({ id, title, description, summary, children }: { id: string; title: string; description: ReactNode; summary?: ReactNode; children: ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="scroll-mt-4 rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
      <header className="border-b border-[var(--divider)] px-5 py-3.5">
        <h2 id={`${id}-title`} className="text-[14px] font-semibold leading-5">{title}</h2>
        <p className="mt-0.5 text-[13px] text-[var(--muted)]">{description}</p>
      </header>
      <div className="space-y-5 px-5 py-4">{children}</div>
      {summary && <footer className="border-t border-[var(--divider)] bg-[var(--surface-2)] px-5 py-2.5 text-[13px] text-[var(--muted)] [border-radius:0_0_12px_12px]">{summary}</footer>}
    </section>
  );
}

/** A labelled group of controls that is not a single input (a list of checkboxes, a set of radio cards). */
export function Group({ label, hint, error, children }: { label: ReactNode; hint?: ReactNode; error?: ReactNode; children: ReactNode }) {
  const id = useId();
  return (
    <div role="group" aria-labelledby={id} className="flex flex-col gap-1.5">
      <span id={id} className="font-medium">{label}</span>
      {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
      {children}
      {error && <span role="alert" className="text-[12px] text-[var(--err)]">{error}</span>}
    </div>
  );
}

/** A switch with a title and the sentence of what it does, on one row. */
export function SwitchRow({ label, description, checked, onChange }: { label: string; description: ReactNode; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <div className="flex items-start justify-between gap-6">
      <div className="min-w-0">
        <div className="font-medium">{label}</div>
        <div className="text-[12px] text-[var(--muted)]">{description}</div>
      </div>
      <Toggle checked={checked} onChange={onChange} label={label} />
    </div>
  );
}

export type RadioOption<V extends string> = { value: V; title: string; description: ReactNode };

/** Mutually exclusive choices shown as cards, each with its plain explanation. */
export function RadioCards<V extends string>({ label, value, options, onChange, columns = 1 }: { label: string; value: V; options: RadioOption<V>[]; onChange: (v: V) => void; columns?: 1 | 2 | 3 }) {
  const name = useId();
  const grid = columns === 3 ? "sm:grid-cols-3" : columns === 2 ? "sm:grid-cols-2" : "";
  return (
    <div role="radiogroup" aria-label={label} className={cx("grid gap-2", grid)}>
      {options.map((o) => {
        const on = o.value === value;
        return (
          <label key={o.value} className={cx("flex cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2.5 has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-60",
            on ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--line)] hover:border-[var(--muted)]", "has-[:focus-visible]:shadow-[0_0_0_3px_var(--ring)]")}>
            <input type="radio" name={name} value={o.value} checked={on} onChange={() => onChange(o.value)} className="mt-0.5 size-4 shrink-0 accent-[var(--accent)]" />
            <span className="min-w-0">
              <span className="block font-medium">{o.title}</span>
              <span className="block text-[12px] text-[var(--muted)]">{o.description}</span>
            </span>
          </label>
        );
      })}
    </div>
  );
}

/** Whole-number input that keeps what is typed (including an empty box) and only reports valid numbers inside [min, max]. */
export function NumberField({ label, value, onChange, max, min = 0, suffix, hint, error }:
  { label: string; value: number; onChange: (n: number) => void; max: number; min?: number; suffix?: string; hint?: ReactNode; error?: ReactNode }) {
  const [text, setText] = useState(String(value));
  const [seen, setSeen] = useState(value);
  if (value !== seen) { // changed from outside (rollback, reload): show it unless the box already holds that number
    setSeen(value);
    if (Number(text) !== value || text.trim() === "") setText(String(value));
  }
  const n = Number(text);
  const bad = text.trim() === "" || !Number.isInteger(n) || n < min || n > max;
  const id = useId();
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="font-medium">{label}</label>
      <Input id={id} type="text" inputMode="numeric" value={text} invalid={bad || !!error} wrapperClassName="w-[180px]" className="tnum" onBlur={() => setText(String(value))}
        onChange={(e) => {
          setText(e.target.value);
          const next = Number(e.target.value);
          if (e.target.value.trim() !== "" && Number.isInteger(next) && next >= min && next <= max) onChange(next);
        }}
        trailing={suffix ? <span className="text-[12px]">{suffix}</span> : undefined} aria-describedby={`${id}-hint`} />
      <span id={`${id}-hint`} className={cx("text-[12px]", bad || error ? "text-[var(--err)]" : "text-[var(--muted)]")}>
        {error ?? (bad ? `Enter a whole number from ${min.toLocaleString()} to ${max.toLocaleString()}.` : hint)}
      </span>
    </div>
  );
}

/** Pick any number of names from a known list. Names already in `value` that are not in the list stay visible (flagged) so nothing is dropped silently. */
export function NameChecklist({ label, options, value, onChange, empty, missingNote, extra }:
  { label: string; options: { name: string; detail?: string }[]; value: string[]; onChange: (v: string[]) => void; empty: ReactNode; missingNote: string; extra?: ReactNode }) {
  const known = new Set(options.map((o) => o.name));
  const missing = value.filter((v) => !known.has(v));
  const toggle = (name: string, on: boolean) => onChange(on ? [...value, name] : value.filter((v) => v !== name));
  const rows = [...options, ...missing.map((name) => ({ name, detail: missingNote }))];
  return (
    <div className="space-y-1">
      {rows.length === 0 && <div className="text-[13px] text-[var(--muted)]">{empty}</div>}
      <ul aria-label={label} className="max-h-[220px] space-y-0.5 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-1.5 empty:hidden">
        {rows.map((o) => (
          <li key={o.name} className="rounded-md px-2 py-1 hover:bg-[var(--hover)]">
            <Check checked={value.includes(o.name)} onChange={(on) => toggle(o.name, on)}>
              <span className="mono">{o.name}</span>{o.detail && <>{" "}<span className="ml-2 text-[12px] text-[var(--muted)]">{o.detail}</span></>}
            </Check>
          </li>
        ))}
      </ul>
      {extra}
    </div>
  );
}
