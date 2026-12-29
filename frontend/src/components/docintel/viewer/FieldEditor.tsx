// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Check, Plus, Trash2, X } from "lucide-react";
import { Button, IconButton, Input, TextArea } from "@/components/shell";
import { inputCls } from "@/components/ml/ui";
import type { FieldSpec } from "../types";
import { isNumeric, parseText, toText } from "./fieldInput";

/** What an input of one field type needs: the type, and the allowed values of an enum. */
export type ColumnSpec = { name: string; type: string; options: string[] | null };

/** Enter saves and Escape cancels, except while a button has the focus (it keeps its own keys). Shift+Enter breaks a line in a text area. */
function editKeys(save: () => void, cancel: () => void) {
  return (e: KeyboardEvent<HTMLElement>) => {
    const el = e.target as HTMLElement;
    if (e.key === "Escape") { e.stopPropagation(); cancel(); return; }
    if (e.key !== "Enter" || el.tagName === "BUTTON" || (el.tagName === "TEXTAREA" && e.shiftKey)) return;
    e.preventDefault();
    save();
  };
}

/** One input for a value of a field type: a date picker, a choice for booleans and enums, a number box, a text box or text area. */
function ValueInput({ type, options, value, onChange, label, multiline }: { type: string; options: string[] | null; value: string; onChange: (v: string) => void; label: string; multiline?: boolean }) {
  if (type === "boolean" || (type === "enum" && options)) {
    const list = type === "boolean" ? [{ v: "true", l: "Yes" }, { v: "false", l: "No" }] : (options ?? []).map((o) => ({ v: o, l: o }));
    if (value && !list.some((o) => o.v === value)) list.push({ v: value, l: value });
    return (
      <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} className={inputCls}>
        <option value="">No value</option>
        {list.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
      </select>
    );
  }
  if (type === "date") return <input type="date" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} className={inputCls} />;
  if (multiline || type === "array" || type === "object") return <TextArea aria-label={label} value={value} rows={type === "array" || type === "object" ? 5 : 3} onChange={(e) => onChange(e.target.value)} className={type === "array" || type === "object" ? "font-mono text-[12px]" : undefined} />;
  return <Input aria-label={label} value={value} inputMode={isNumeric(type) && type !== "currency" ? "decimal" : undefined} onChange={(e) => onChange(e.target.value)} wrapperClassName="w-full" />;
}

/** Inline correction of one value. Saves with Enter or the check button, cancels with Escape. An empty input records "no value". */
export function FieldEditor({ type, spec, initial, label, onSave, onCancel }: { type: string; spec?: FieldSpec; initial: unknown; label: string; onSave: (value: unknown) => Promise<void>; onCancel: () => void }) {
  const [text, setText] = useState(() => toText(type, initial));
  const [multiline] = useState(() => type === "string" && (text.includes("\n") || text.length > 80));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = box.current?.querySelector<HTMLInputElement>("input, textarea, select");
    el?.focus();
    el?.select?.();
  }, []);

  const sending = useRef(false);
  const save = async () => {
    if (sending.current) return; // Enter pressed twice, or Enter and the check button, while the first request is still running
    const p = parseText(type, text);
    if (!p.ok) { setError(p.error); return; }
    sending.current = true;
    setBusy(true);
    try {
      await onSave(p.value);
    } catch {
      sending.current = false;
      setBusy(false); // the caller already reported the failure; the value stays open for another try
    }
  };

  return (
    <div ref={box} className="flex flex-col gap-1" onKeyDown={(e) => editKeys(() => void save(), onCancel)(e)}>
      <div className="flex items-start gap-1.5">
        <div className="min-w-0 flex-1"><ValueInput type={type} options={spec?.enum ?? null} value={text} onChange={(v) => { setText(v); setError(null); }} label={label} multiline={multiline} /></div>
        <IconButton label="Save value" icon={<Check />} onClick={() => void save()} disabled={busy} className="text-[var(--ok)]" />
        <IconButton label="Cancel editing" icon={<X />} onClick={onCancel} disabled={busy} />
      </div>
      {error && <span role="alert" className="text-[12px] text-[var(--err)]">{error}</span>}
      <span className="text-[11px] text-[var(--faint)]">Enter saves, Escape cancels. Leave it empty to record that there is no value.</span>
    </div>
  );
}

/** Editor of the rows of an array field: every cell is an input of its column type, rows can be added and removed. */
export function ArrayEditor({ columns, rows, label, onSave, onCancel }: { columns: ColumnSpec[]; rows: Record<string, unknown>[]; label: string; onSave: (value: Record<string, unknown>[]) => Promise<void>; onCancel: () => void }) {
  const [draft, setDraft] = useState<Record<string, string>[]>(() => rows.map((r) => Object.fromEntries(columns.map((c) => [c.name, toText(c.type, r[c.name])]))));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);

  const save = async () => {
    if (sending.current) return;
    const out: Record<string, unknown>[] = [];
    for (const [i, row] of draft.entries()) {
      const values: Record<string, unknown> = {};
      for (const c of columns) {
        const p = parseText(c.type, row[c.name] ?? "");
        if (!p.ok) { setError(`Row ${i + 1}, ${c.name}: ${p.error}`); return; }
        values[c.name] = p.value;
      }
      out.push(values);
    }
    sending.current = true;
    setBusy(true);
    try {
      await onSave(out);
    } catch {
      sending.current = false;
      setBusy(false);
    }
  };
  const set = (i: number, name: string, v: string) => { setDraft((d) => d.map((r, k) => (k === i ? { ...r, [name]: v } : r))); setError(null); };

  return (
    <div className="flex flex-col gap-2" onKeyDown={(e) => editKeys(() => void save(), onCancel)(e)}>
      <div className="overflow-auto rounded-lg border border-[var(--line)]">
        <table className="w-full border-collapse text-[13px]">
          <thead>
            <tr>
              {columns.map((c) => <th key={c.name} scope="col" className="whitespace-nowrap border-b border-[var(--line)] bg-[var(--surface-3)] px-2 py-1.5 text-left text-[12px] font-semibold text-[var(--muted)]">{c.name}</th>)}
              <th className="w-10 border-b border-[var(--line)] bg-[var(--surface-3)]"><span className="sr-only">Remove row</span></th>
            </tr>
          </thead>
          <tbody>
            {draft.map((row, i) => (
              <tr key={i}>
                {columns.map((c) => (
                  <td key={c.name} className="min-w-[132px] border-b border-[var(--divider)] p-1 align-top">
                    <ValueInput type={c.type} options={c.options} value={row[c.name] ?? ""} onChange={(v) => set(i, c.name, v)} label={`${label}, row ${i + 1}, ${c.name}`} />
                  </td>
                ))}
                <td className="border-b border-[var(--divider)] p-1 text-center align-top">
                  <IconButton label={`Remove row ${i + 1}`} icon={<Trash2 />} size="sm" onClick={() => { setDraft((d) => d.filter((_, k) => k !== i)); setError(null); }} />
                </td>
              </tr>
            ))}
            {draft.length === 0 && <tr><td colSpan={columns.length + 1} className="px-3 py-4 text-center text-[var(--muted)]">No rows. Add one, or save to record that there are none.</td></tr>}
          </tbody>
        </table>
      </div>
      {error && <span role="alert" className="text-[12px] text-[var(--err)]">{error}</span>}
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" icon={<Plus />} onClick={() => setDraft((d) => [...d, Object.fromEntries(columns.map((c) => [c.name, ""]))])}>Add row</Button>
        <div className="ml-auto flex items-center gap-2">
          <Button size="sm" onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button size="sm" variant="primary" icon={<Check />} loading={busy} onClick={() => void save()}>Save rows</Button>
        </div>
      </div>
    </div>
  );
}
