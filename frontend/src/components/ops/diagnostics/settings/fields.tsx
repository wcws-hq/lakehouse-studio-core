// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, X } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { Toggle } from "@/components/admin/ui";
import { Button, Input, cx } from "@/components/shell";
import { LIMITS, type Editable, type LimitPath } from "./model";

/** What every settings section receives: the draft, a way to change it, the field messages, and whether the caller may edit. */
export type SectionProps = { d: Editable; set: (change: (d: Editable) => void) => void; errors: Record<string, string>; ro: boolean };

/** A label with its hint on the left and the control on the right; stacks on narrow screens. `error` shows under the control. */
export function Row({ label, hint, error, children, htmlFor }: { label: ReactNode; hint?: ReactNode; error?: string; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="grid gap-x-6 gap-y-1.5 border-b border-[var(--divider)] py-3 first:pt-0 last:border-b-0 last:pb-0 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="min-w-0">
        <label htmlFor={htmlFor} className="text-[13px] font-medium">{label}</label>
        {hint && <p className="mt-0.5 text-[12px] leading-4 text-[var(--muted)]">{hint}</p>}
      </div>
      <div className="min-w-0 md:justify-self-end md:text-right">
        {children}
        {error && <p role="alert" className="mt-1 text-[12px] text-[var(--err)] md:text-right">{error}</p>}
      </div>
    </div>
  );
}

export function Switch({ label, hint, checked, onChange, disabled, error }: { label: string; hint?: ReactNode; checked: boolean; onChange: (v: boolean) => void; disabled: boolean; error?: string }) {
  return <Row label={label} hint={hint} error={error}><Toggle checked={checked} onChange={onChange} label={label} disabled={disabled} /></Row>;
}

/** A whole number with its unit; the draft holds NaN while the box is empty so Save stays off until it is filled. */
export function NumberField({ path, label, hint, value, onChange, disabled, error }: { path: LimitPath; label: string; hint?: ReactNode; value: number; onChange: (v: number) => void; disabled: boolean; error?: string }) {
  const id = useId();
  const { min, max, unit } = LIMITS[path];
  return (
    <Row label={label} hint={hint} error={error} htmlFor={id}>
      <span className="inline-flex items-center gap-2">
        <Input id={id} type="number" inputMode="numeric" min={min} max={max} step={1} value={Number.isNaN(value) ? "" : value} disabled={disabled} invalid={!!error} aria-invalid={!!error}
          onChange={(e) => onChange(e.target.value === "" ? Number.NaN : Number(e.target.value))} wrapperClassName="w-32" className="tnum text-right" />
        <span className="w-24 text-left text-[12px] text-[var(--muted)]">{unit}</span>
      </span>
    </Row>
  );
}

/** A removable chip. */
function Chip({ children, onRemove, disabled, label }: { children: ReactNode; onRemove: () => void; disabled: boolean; label: string }) {
  return (
    <span className="inline-flex h-6 items-center gap-1 rounded-full bg-[var(--tag-bg)] pl-2.5 pr-1 text-[12px] shadow-[inset_0_0_0_1px_var(--line)]">
      <span className="mono">{children}</span>
      <button type="button" aria-label={`Remove ${label}`} disabled={disabled} onClick={onRemove} className="flex size-4 items-center justify-center rounded-full text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] disabled:opacity-40"><X size={12} /></button>
    </span>
  );
}

/**
 * A list of short values as chips with an add box. `check` returns a message for a value that cannot be added (shown under the box)
 * or null when it is fine; adding the same value twice is ignored.
 */
export function ChipEditor({ items, onChange, disabled, placeholder, label, check, extra }:
  { items: string[]; onChange: (next: string[]) => void; disabled: boolean; placeholder: string; label: string; check: (v: string) => string | null; extra?: ReactNode }) {
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const add = () => {
    const v = text.trim();
    if (!v) return;
    const bad = check(v);
    if (bad) { setProblem(bad); return; }
    if (!items.includes(v)) onChange([...items, v]);
    setText("");
    setProblem(null);
  };
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1.5 md:justify-end" aria-label={label} role="list">
        {items.length === 0 && <span className="text-[12px] text-[var(--muted)]">None</span>}
        {items.map((v) => <span key={v} role="listitem"><Chip label={v} disabled={disabled} onRemove={() => onChange(items.filter((x) => x !== v))}>{v}</Chip></span>)}
      </div>
      <div className="flex flex-wrap items-center gap-2 md:justify-end">
        <Input value={text} disabled={disabled} placeholder={placeholder} aria-label={`Add to ${label}`} invalid={!!problem} wrapperClassName="w-44" onChange={(e) => { setText(e.target.value); setProblem(null); }}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }} />
        <Button size="sm" icon={<Plus />} disabled={disabled || !text.trim()} onClick={add}>Add</Button>
        {extra}
      </div>
      {problem && <p role="alert" className="text-[12px] text-[var(--err)]">{problem}</p>}
    </div>
  );
}

/** Small heading inside a section card. */
export function Sub({ children, className }: { children: ReactNode; className?: string }) {
  return <h4 className={cx("mb-1 mt-4 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)] first:mt-0", className)}>{children}</h4>;
}
