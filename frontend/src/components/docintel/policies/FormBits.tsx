// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type KeyboardEvent, type ReactNode } from "react";
import { Plus, X } from "lucide-react";
import { Button, IconButton, Input, cx } from "@/components/shell";

/** A label above a control that is not a text input (a select, a group); text inputs use the shell `Field`. */
export function Labeled({ label, hint, children, className }: { label: string; hint?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <div className={cx("flex min-w-0 flex-col gap-1", className)} role="group" aria-label={label}>
      <span className="font-medium">{label}</span>
      {children}
      {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
    </div>
  );
}

/** Tags as removable chips; Enter or a comma adds the typed text, Backspace on an empty box removes the last one. */
export function TagInput({ label, values, onChange, placeholder, disabled, hint }: { label: string; values: string[]; onChange: (v: string[]) => void; placeholder?: string; disabled?: boolean; hint?: ReactNode }) {
  const [text, setText] = useState("");
  const add = () => {
    const parts = text.split(",").map((t) => t.trim()).filter((t) => t && !values.includes(t));
    if (parts.length) onChange([...values, ...parts]);
    setText("");
  };
  const keys = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); }
    else if (e.key === "Backspace" && text === "" && values.length) onChange(values.slice(0, -1));
  };
  return (
    <div className="flex min-w-0 flex-col gap-1" role="group" aria-label={label}>
      <span className="font-medium">{label}</span>
      <div className="flex flex-wrap gap-1.5">
        {values.map((v) => (
          <span key={v} className="inline-flex h-6 items-center gap-1 rounded-md bg-[var(--tag-bg)] pl-2 pr-1 text-[12px] shadow-[inset_0_0_0_1px_var(--line)]">
            <span className="max-w-[200px] truncate">{v}</span>
            {!disabled && <button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(values.filter((x) => x !== v))} className="flex cursor-pointer rounded text-[var(--muted)] hover:text-[var(--text)]"><X size={12} /></button>}
          </span>
        ))}
      </div>
      {!disabled && <Input aria-label={`Add to ${label}`} value={text} placeholder={placeholder ?? "Type and press Enter"} onChange={(e) => setText(e.target.value)} onKeyDown={keys} onBlur={add} />}
      {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
    </div>
  );
}

const rowsOf = (map: Record<string, string>): [string, string][] => Object.entries(map);

/** Name and value pairs (job parameters, table columns). A row without a name is kept while it is being typed but not stored. */
export function MapEditor({ label, value, onChange, keyLabel, valueLabel, keyPlaceholder, valuePlaceholder, disabled, hint }: {
  label: string;
  value: Record<string, string>;
  onChange: (next: Record<string, string>) => void;
  keyLabel: string;
  valueLabel: string;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  disabled?: boolean;
  hint?: ReactNode;
}) {
  const [rows, setRows] = useState<[string, string][]>(() => rowsOf(value));
  const stored = JSON.stringify(value);
  const [seen, setSeen] = useState(stored);
  // A change that did not come from this editor (discard, the JSON tab) replaces the rows; one that did leaves them as typed.
  if (seen !== stored) {
    setSeen(stored);
    if (JSON.stringify(Object.fromEntries(rows.filter(([k]) => k !== ""))) !== stored) setRows(rowsOf(value));
  }
  const commit = (next: [string, string][]) => {
    setRows(next);
    onChange(Object.fromEntries(next.filter(([k]) => k !== "")));
  };
  return (
    <div className="flex min-w-0 flex-col gap-1.5" role="group" aria-label={label}>
      <span className="font-medium">{label}</span>
      {rows.map(([k, v], i) => (
        <div key={i} className="flex items-center gap-2">
          <Input aria-label={`${keyLabel} ${i + 1}`} wrapperClassName="w-[38%] shrink-0" value={k} placeholder={keyPlaceholder ?? keyLabel} disabled={disabled}
            onChange={(e) => commit(rows.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} />
          <Input aria-label={`${valueLabel} ${i + 1}`} wrapperClassName="min-w-0 flex-1" value={v} placeholder={valuePlaceholder ?? valueLabel} disabled={disabled}
            onChange={(e) => commit(rows.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
          {!disabled && <IconButton size="sm" label={`Remove ${keyLabel.toLowerCase()} ${i + 1}`} icon={<X />} onClick={() => commit(rows.filter((_, j) => j !== i))} />}
        </div>
      ))}
      {!disabled && <div><Button size="sm" icon={<Plus />} onClick={() => commit([...rows, ["", ""]])}>Add {keyLabel.toLowerCase()}</Button></div>}
      {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
    </div>
  );
}
