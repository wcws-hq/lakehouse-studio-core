// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type KeyboardEvent, type ReactNode } from "react";
import { X } from "lucide-react";
import { Input, cx } from "@/components/shell";

/** A list of short texts: type one and press Enter or a comma (a pasted list splits on commas and line breaks), remove with the x or Backspace in the empty box. */
export function ChipsInput({ values, onChange, label, placeholder, disabled, mono }: {
  values: string[];
  onChange: (next: string[]) => void;
  label: string;
  placeholder?: string;
  disabled?: boolean;
  mono?: boolean;
}) {
  const [text, setText] = useState("");

  const commit = (raw: string) => {
    const parts = raw.split(/[,\n]/).map((p) => p.trim()).filter(Boolean);
    if (parts.length === 0) { setText(""); return; }
    onChange([...values, ...parts.filter((p, i) => !values.includes(p) && parts.indexOf(p) === i)]);
    setText("");
  };
  const keys = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" || e.key === ",") { if (text.trim()) { e.preventDefault(); commit(text); } }
    else if (e.key === "Backspace" && text === "" && values.length > 0) onChange(values.slice(0, -1));
  };

  return (
    <div className="flex flex-col gap-1.5">
      {values.length > 0 && (
        <ul aria-label={label} className="flex flex-wrap gap-1.5">
          {values.map((v, i) => (
            <li key={`${v}-${i}`} className={cx("inline-flex max-w-full items-center gap-1 rounded-md bg-[var(--tag-bg)] py-0.5 pl-2 pr-1 text-[12px] leading-4 shadow-[inset_0_0_0_1px_var(--line)]", mono && "font-mono")}>
              <span className="truncate">{v}</span>
              {!disabled && (
                <button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(values.filter((_, k) => k !== i))}
                  className="flex size-4 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"><X size={12} /></button>
              )}
            </li>
          ))}
        </ul>
      )}
      {!disabled && (
        <Input aria-label={`Add to ${label}`} value={text} placeholder={placeholder ?? "Type a value and press Enter"} onChange={(e) => setText(e.target.value)} onKeyDown={keys}
          onBlur={() => commit(text)} onPaste={(e) => { const t = e.clipboardData.getData("text"); if (/[,\n]/.test(t)) { e.preventDefault(); commit(text + t); } }} className={mono ? "font-mono" : undefined} />
      )}
    </div>
  );
}

/** A number or nothing: an empty box is `null`, so an optional limit can be removed again. */
export function NumberInput({ value, onChange, label, min, max, step, disabled, placeholder, invalid }: {
  value: number | null | undefined;
  onChange: (v: number | null) => void;
  label: string;
  min?: number;
  max?: number;
  step?: number;
  disabled?: boolean;
  placeholder?: string;
  invalid?: boolean;
}) {
  return (
    <Input type="number" inputMode="decimal" aria-label={label} value={value ?? ""} min={min} max={max} step={step} disabled={disabled} placeholder={placeholder} invalid={invalid}
      onChange={(e) => { const t = e.target.value; onChange(t === "" || !Number.isFinite(Number(t)) ? null : Number(t)); }} wrapperClassName="w-full" />
  );
}

/** A labeled block of the inspector: a small caps heading with the controls under it. */
export function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3 border-t border-[var(--divider)] pt-4 first:border-t-0 first:pt-0">
      <div>
        <h3 className="text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{title}</h3>
        {hint && <p className="mt-0.5 text-[12px] text-[var(--muted)]">{hint}</p>}
      </div>
      {children}
    </section>
  );
}

/** Label, control and hint for controls that hold several buttons (chips): a plain group, because a wrapping label would forward clicks to the first button inside. */
export function Block({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={label} className="flex flex-col gap-1">
      <span className="font-medium">{label}</span>
      {children}
      {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
    </div>
  );
}
