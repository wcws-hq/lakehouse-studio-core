// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";

/** A group of radio choices, each with a title and a sentence that says what it does. */
export function RadioList<T extends string>({ name, label, value, options, disabled, onPick }: {
  name: string; label: string; value: T; options: { value: T; label: string; text: string }[]; disabled?: boolean; onPick: (v: T) => void;
}) {
  return (
    <fieldset className="py-3" disabled={disabled}>
      <legend className="sr-only">{label}</legend>
      {options.map((o) => (
        <label key={o.value} className="flex cursor-pointer items-start gap-3 py-2 has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-60">
          <input type="radio" name={name} value={o.value} checked={value === o.value} onChange={() => onPick(o.value)} className="mt-1 size-4 shrink-0 accent-[var(--accent)]" />
          <span className="min-w-0">
            <span className="block text-[13px] font-medium leading-5">{o.label}</span>
            <span className="block text-[13px] leading-5 text-[var(--muted)]">{o.text}</span>
          </span>
        </label>
      ))}
    </fieldset>
  );
}
