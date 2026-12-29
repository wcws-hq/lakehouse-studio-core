// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check } from "lucide-react";
import { Field, Input } from "@/components/shell";
import { CONTROL, HEX, textOn } from "./ui";

/** Brand accent presets. These are data the server stores as the account accent, so they are the one place literal colors belong. */
const PRESETS: { name: string; hex: string }[] = [
  { name: "Blue", hex: "#2563eb" },
  { name: "Violet", hex: "#7c3aed" },
  { name: "Cyan", hex: "#0e7490" },
  { name: "Emerald", hex: "#047857" },
  { name: "Amber", hex: "#b45309" },
  { name: "Rose", hex: "#be123c" },
  { name: "Slate", hex: "#475569" },
];

/** Accent color: preset swatches plus a hex field. An empty value keeps the default Lakehouse Studio colors. */
export default function AccentPicker({ value, onChange, error }: { value: string; onChange: (v: string) => void; error?: string }) {
  const valid = HEX.test(value);
  const current = value.toLowerCase();
  return (
    <div>
      <div className="font-medium" id="accent-label">Accent color</div>
      <div role="group" aria-labelledby="accent-label" className="mt-1 flex flex-wrap items-center gap-2">
        <button type="button" aria-pressed={value === ""} aria-label="Default colors" onClick={() => onChange("")}
          className={`flex h-8 cursor-pointer items-center rounded-full border px-3 text-[12px] outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)] ${value === "" ? "border-[var(--accent)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)] text-[var(--muted)] hover:border-[var(--muted)]"}`}>
          Default
        </button>
        {PRESETS.map((p) => {
          const on = current === p.hex;
          return (
            <button key={p.hex} type="button" aria-pressed={on} aria-label={`${p.name} ${p.hex}`} title={p.name} onClick={() => onChange(p.hex)}
              style={{ background: p.hex, color: textOn(p.hex) }}
              className={`flex size-8 cursor-pointer items-center justify-center rounded-full border-2 outline-none transition-shadow focus-visible:shadow-[0_0_0_3px_var(--ring)] ${on ? "border-[var(--text)]" : "border-transparent hover:shadow-[0_0_0_2px_var(--line-strong)]"}`}>
              {on && <Check size={14} strokeWidth={3} aria-hidden />}
            </button>
          );
        })}
      </div>
      <div className="mt-2 flex items-start gap-3">
        <Field className="w-40" error={error ?? (value !== "" && !valid ? "Use six hex digits, like #2563eb" : undefined)}>
          <Input aria-label="Accent color as hex" name="brand-accent" autoComplete="off" spellCheck={false} placeholder="#2563eb" maxLength={7}
            value={value} invalid={!!error || (value !== "" && !valid)} onChange={(e) => onChange(e.target.value.trim())}
            onBlur={() => { if (/^[0-9a-f]{6}$/i.test(value)) onChange(`#${value}`); }} wrapperClassName={CONTROL} />
        </Field>
        <span aria-hidden className="mt-1.5 inline-flex h-7 items-center rounded-full px-3 text-[12px] font-semibold"
          style={valid ? { background: value, color: textOn(value) } : undefined}>
          <span className={valid ? "" : "rounded-full border border-[var(--control-border)] px-3 py-1 text-[var(--muted)]"}>{valid ? "Button" : "Default"}</span>
        </span>
      </div>
    </div>
  );
}
