// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Pencil, Undo2 } from "lucide-react";
import { Badge, EmptyState, IconButton, Input, TextArea, cx } from "@/components/shell";
import { ConfidenceBar, StatusChip, fmtPct } from "../ui";
import { editText, needsAttention, parseInput, showValue, type FieldRow } from "./fields";

function FieldEditor({ row, current, onCommit, onCancel, onSubmit }: {
  row: FieldRow; current: unknown; onCommit: (v: unknown) => void; onCancel: () => void; onSubmit: () => void;
}) {
  const [text, setText] = useState(editText(current));
  const [error, setError] = useState<string | null>(null);
  const finished = useRef(false); // Enter and Escape unmount the editor, which must not commit a second time on blur
  const structured = row.type === "array" || row.type === "object";

  const commit = (): boolean => {
    if (finished.current) return true;
    const parsed = parseInput(row.type, text);
    if (!parsed.ok) { setError(parsed.error); return false; }
    finished.current = true;
    onCommit(parsed.value);
    return true;
  };
  const keys = (e: KeyboardEvent) => {
    const mod = e.metaKey || e.ctrlKey;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finished.current = true; onCancel(); }
    else if (e.key === "Enter" && mod) { e.preventDefault(); if (commit()) onSubmit(); }
    else if (e.key === "Enter" && !structured && !e.shiftKey) { e.preventDefault(); commit(); }
  };
  const label = `Value of ${row.name}`;
  return (
    <div className="flex flex-col gap-1">
      {row.type === "boolean" ? (
        <select autoFocus aria-label={label} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={keys} onBlur={() => void commit()}
          className="h-8 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 text-[13px] outline-none focus:border-[var(--accent)]">
          <option value="">(empty)</option><option value="true">Yes</option><option value="false">No</option>
        </select>
      ) : structured ? (
        <TextArea autoFocus aria-label={label} value={text} rows={5} spellCheck={false} className="font-mono text-[12px]" invalid={!!error}
          onChange={(e) => { setText(e.target.value); setError(null); }} onKeyDown={keys} onBlur={() => void commit()} />
      ) : (
        <Input autoFocus aria-label={label} value={text} invalid={!!error} wrapperClassName="w-full" spellCheck={false}
          onChange={(e) => { setText(e.target.value); setError(null); }} onKeyDown={keys} onBlur={() => void commit()} />
      )}
      {error ? <span role="alert" className="text-[12px] text-[var(--err)]">{error}</span>
        : <span className="text-[12px] text-[var(--muted)]">{structured ? "Ctrl or Cmd + Enter saves. Esc cancels." : "Enter saves. Esc cancels. Empty clears the value."}</span>}
    </div>
  );
}

/**
 * The proposed fields of the item: value, confidence and what is wrong with it, with edit in place. Rows can be reached with Tab; `n` and `p` of the
 * review screen move between them. Focusing a row selects the field in the document viewer.
 */
export function FieldsPanel({ rows, original, edits, readOnly, focused, onFocus, onEdit, onSubmit }: {
  rows: FieldRow[]; original: Record<string, unknown>; edits: Record<string, unknown>; readOnly: boolean; focused: string | null;
  onFocus: (name: string | null) => void; onEdit: (name: string, value: unknown) => void; onSubmit: () => void;
}) {
  const [editing, setEditing] = useState<string | null>(null);
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  const list = useRef<HTMLUListElement>(null);
  const flagged = useMemo(() => rows.filter(needsAttention).length, [rows]);
  const shown = flaggedOnly ? rows.filter((r) => needsAttention(r) || r.name in edits) : rows;

  useEffect(() => {
    if (focused) list.current?.querySelector(`[data-field="${CSS.escape(focused)}"]`)?.scrollIntoView({ block: "nearest" });
  }, [focused]);

  const backToValue = (name: string) => requestAnimationFrame(() => list.current?.querySelector<HTMLElement>(`[data-field-value="${CSS.escape(name)}"]`)?.focus());
  const finish = (name: string) => { setEditing(null); backToValue(name); };

  if (rows.length === 0) {
    return <EmptyState compact art="list" title="No fields were proposed" description="The run extracted no fields. If this project has an extraction schema, process the document again; the label can still be corrected." />;
  }
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2 text-[12px] text-[var(--muted)]">
        <span>{rows.length} fields{flagged > 0 ? `, ${flagged} need attention` : ""}</span>
        {flagged > 0 && flagged < rows.length && (
          <label className="ml-auto flex cursor-pointer items-center gap-1.5">
            <input type="checkbox" checked={flaggedOnly} onChange={(e) => setFlaggedOnly(e.target.checked)} className="size-3.5 accent-[var(--accent)]" />Only fields needing attention
          </label>
        )}
      </div>
      <ul ref={list} aria-label="Proposed fields" className="flex flex-col gap-1.5">
        {shown.map((r) => {
          const edited = r.name in edits;
          const value = edited ? edits[r.name] : r.value;
          const attention = needsAttention(r);
          return (
            <li key={r.name} data-field={r.name} onFocusCapture={() => onFocus(r.name)}
              className={cx("rounded-lg border bg-[var(--surface-2)] px-3 py-2", focused === r.name ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]" : attention && !edited ? "border-[var(--accent-5-line)]" : "border-[var(--line)]")}>
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span className="min-w-0 truncate font-medium" title={r.name}>{r.name}</span>
                <span className="text-[11px] text-[var(--faint)]">{r.type}</span>
                {r.status !== "found" && <StatusChip status={r.status} />}
                {edited && <Badge tone="info">Edited</Badge>}
                <span className="ml-auto"><ConfidenceBar value={r.confidence} compact label={`Confidence of ${r.name}`} /></span>
              </div>
              {editing === r.name ? (
                <div className="mt-1.5">
                  <FieldEditor row={r} current={value} onCancel={() => finish(r.name)} onSubmit={onSubmit}
                    onCommit={(v) => { onEdit(r.name, v); finish(r.name); }} />
                </div>
              ) : (
                <div className="mt-1 flex items-start gap-1">
                  {readOnly ? (
                    <span className="min-w-0 flex-1 break-words py-1 text-[13px]">{showValue(value) || <span className="text-[var(--faint)]">(empty)</span>}</span>
                  ) : (
                    <button type="button" data-field-value={r.name} onClick={() => setEditing(r.name)} aria-label={`${r.name}: ${showValue(value) || "empty"}. Edit`}
                      className="group/value flex min-h-8 min-w-0 flex-1 cursor-text items-start gap-1.5 rounded px-1 py-1 text-left hover:bg-[var(--hover)]">
                      <span className="min-w-0 flex-1 break-words text-[13px]">{showValue(value) || <span className="text-[var(--faint)]">(empty)</span>}</span>
                      <Pencil size={12} aria-hidden className="mt-1 shrink-0 text-[var(--faint)] opacity-0 group-hover/value:opacity-100 group-focus-visible/value:opacity-100" />
                    </button>
                  )}
                  {edited && !readOnly && <IconButton label={`Restore the proposed value of ${r.name}`} icon={<Undo2 />} size="sm" onClick={() => onEdit(r.name, original[r.name])} />}
                </div>
              )}
              {edited && <p className="mt-0.5 break-words px-1 text-[12px] text-[var(--muted)]">Proposed: {showValue(r.value) || "(empty)"}</p>}
              {r.errors.length > 0 && <ul className="mt-1 px-1 text-[12px] text-[var(--err)]">{r.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>}
              {!readOnly && r.status === "ambiguous" && r.candidates.length > 0 && (
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5 px-1" role="group" aria-label={`Other candidates for ${r.name}`}>
                  <span className="text-[12px] text-[var(--muted)]">Other candidates</span>
                  {r.candidates.map((c, i) => (
                    <button key={i} type="button" onClick={() => onEdit(r.name, c.value)}
                      className="max-w-full truncate rounded-full border border-[var(--control-border)] px-2 py-0.5 text-[12px] hover:bg-[var(--hover)]" title={showValue(c.value)}>
                      {showValue(c.value)}{c.confidence != null ? ` (${fmtPct(c.confidence)})` : ""}
                    </button>
                  ))}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
