// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { ArrowDown, ArrowUp, ChevronDown, ChevronRight, CircleAlert, CopyPlus, GripVertical, ListTree, Plus, Trash2 } from "lucide-react";
import { Button, EmptyState, IconButton, cx } from "@/components/shell";
import { Kbd } from "../ui";
import type { ExtractionSchema, FieldSpec } from "../types";
import { MAX_DEPTH, duplicateOf, getField, hasChildren, insertField, listAt, moveField, pathKey, removeField, sameParent, type FieldPath, type Issue } from "./fieldModel";
import { TYPE_META, fieldSummary } from "./typeMeta";

type Row = { path: FieldPath; key: string; field: FieldSpec; level: number; open: boolean | null };

/** The visible rows of the tree in display order. `open` is null for a field without children. */
function flatten(fields: FieldSpec[], collapsed: Set<string>, parent: FieldPath, level: number, out: Row[]): Row[] {
  fields.forEach((field, i) => {
    const path = [...parent, i];
    const key = pathKey(path);
    const container = hasChildren(field);
    const open = container ? !collapsed.has(key) : null;
    out.push({ path, key, field, level, open });
    if (container && open) flatten(field.fields, collapsed, path, level + 1, out);
  });
  return out;
}

/**
 * The field list of a schema as an expandable tree. Objects and arrays of rows expand into their properties or columns.
 * Reorder by dragging a row onto a sibling, or with the arrow buttons, or with Alt+Arrow Up and Alt+Arrow Down on a focused row.
 */
export function FieldTree({ schema, selected, onSelect, onChange, issues, readOnly, onAdd }: {
  schema: ExtractionSchema;
  selected: FieldPath | null;
  onSelect: (p: FieldPath | null) => void;
  onChange: (next: ExtractionSchema) => void;
  issues: Map<string, Issue[]>;
  readOnly: boolean;
  /** Adds a field under `parent` (the root for an empty path) and selects it. */
  onAdd: (parent: FieldPath) => void;
}) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [dragging, setDragging] = useState<FieldPath | null>(null);
  const [over, setOver] = useState<string | null>(null);
  const tree = useRef<HTMLDivElement>(null);
  const focusAfter = useRef<string | null>(null);
  const rows = useMemo(() => flatten(schema.fields, collapsed, [], 0, []), [schema.fields, collapsed]);
  // One row is in the tab order: the selected one, or the first when the selection is hidden or empty.
  const tabKey = selected !== null && rows.some((r) => r.key === pathKey(selected)) ? pathKey(selected) : rows[0]?.key;

  // After a keyboard move or delete the tree re-renders; put focus back on the row that took over.
  useEffect(() => {
    const key = focusAfter.current;
    if (key === null) return;
    focusAfter.current = null;
    tree.current?.querySelector<HTMLElement>(`[data-path="${key}"]`)?.focus();
  });

  const toggle = (key: string, open: boolean) => setCollapsed((c) => { const n = new Set(c); if (open) n.delete(key); else n.add(key); return n; });

  const move = (path: FieldPath, to: number) => {
    const count = listAt(schema, path.slice(0, -1)).length;
    if (to < 0 || to >= count || to === path[path.length - 1]) return;
    const next = [...path.slice(0, -1), to];
    onChange(moveField(schema, path, to));
    onSelect(next);
    focusAfter.current = pathKey(next);
  };
  const remove = (path: FieldPath) => {
    onChange(removeField(schema, path));
    const siblings = listAt(schema, path.slice(0, -1)).length - 1;
    const i = path[path.length - 1];
    const next = siblings > 0 ? [...path.slice(0, -1), Math.min(i, siblings - 1)] : path.length > 1 ? path.slice(0, -1) : null;
    onSelect(next);
    focusAfter.current = next ? pathKey(next) : null;
  };
  const duplicate = (path: FieldPath) => {
    const f = getField(schema, path);
    if (!f) return;
    const at = path[path.length - 1] + 1;
    onChange(insertField(schema, path.slice(0, -1), duplicateOf(f, listAt(schema, path.slice(0, -1))), at));
    const next = [...path.slice(0, -1), at];
    onSelect(next);
    focusAfter.current = pathKey(next);
  };

  const keys = (e: KeyboardEvent<HTMLDivElement>, r: Row, index: number) => {
    if (e.target !== e.currentTarget) return; // keys typed in a button or box inside the row are theirs
    const focusRow = (i: number) => { const t = rows[i]; if (t) { e.preventDefault(); onSelect(t.path); tree.current?.querySelector<HTMLElement>(`[data-path="${t.key}"]`)?.focus(); } };
    if (e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
      if (readOnly) return;
      e.preventDefault();
      move(r.path, r.path[r.path.length - 1] + (e.key === "ArrowUp" ? -1 : 1));
    } else if (e.key === "ArrowDown") focusRow(index + 1);
    else if (e.key === "ArrowUp") focusRow(index - 1);
    else if (e.key === "ArrowRight") {
      if (r.open === false) { e.preventDefault(); toggle(r.key, true); } else if (r.open) focusRow(index + 1);
    } else if (e.key === "ArrowLeft") {
      if (r.open) { e.preventDefault(); toggle(r.key, false); }
      else if (r.path.length > 1) focusRow(rows.findIndex((x) => x.key === pathKey(r.path.slice(0, -1))));
    } else if (e.key === "Home") focusRow(0);
    else if (e.key === "End") focusRow(rows.length - 1);
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(r.path); }
    else if (e.key === "Delete" && !readOnly) { e.preventDefault(); remove(r.path); }
  };

  const drop = (e: DragEvent, target: Row) => {
    e.preventDefault();
    setOver(null);
    if (dragging && sameParent(dragging, target.path)) move(dragging, target.path[target.path.length - 1]);
    setDragging(null);
  };

  if (schema.fields.length === 0) {
    return (
      <EmptyState compact art="list" title="No fields yet" description="A schema lists what to extract from a document."
        action={!readOnly ? <Button variant="primary" icon={<Plus />} onClick={() => onAdd([])}>Add a field</Button> : undefined} />
    );
  }

  return (
    <div className="flex min-h-0 flex-col gap-2">
      <div ref={tree} role="tree" aria-label="Fields" className="flex min-h-0 flex-col gap-0.5 overflow-auto">
        {rows.map((r, i) => {
          const isSelected = selected !== null && pathKey(selected) === r.key;
          const found = issues.get(r.key);
          const err = found?.some((x) => x.level === "err");
          const canNest = r.level < MAX_DEPTH && hasChildren(r.field);
          const siblings = listAt(schema, r.path.slice(0, -1)).length;
          const index = r.path[r.path.length - 1];
          return (
            <div key={r.key} role="treeitem" aria-level={r.level + 1} aria-selected={isSelected} aria-expanded={r.open ?? undefined} data-path={r.key}
              tabIndex={r.key === tabKey ? 0 : -1} draggable={!readOnly}
              onClick={() => onSelect(r.path)} onKeyDown={(e) => keys(e, r, i)}
              onDragStart={(e) => { setDragging(r.path); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", r.key); }}
              onDragEnd={() => { setDragging(null); setOver(null); }}
              onDragOver={(e) => { if (dragging && sameParent(dragging, r.path)) { e.preventDefault(); setOver(r.key); } }}
              onDragLeave={() => setOver((o) => (o === r.key ? null : o))}
              onDrop={(e) => drop(e, r)}
              style={{ paddingLeft: 6 + r.level * 16 }}
              className={cx("group relative flex min-h-9 cursor-pointer items-center gap-1.5 rounded-md border py-1 pr-1.5 outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)]",
                isSelected ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-transparent hover:bg-[var(--hover)]",
                over === r.key && "border-[var(--accent)]", dragging && pathKey(dragging) === r.key && "opacity-50")}>
              {!readOnly && <GripVertical size={14} aria-hidden className="shrink-0 cursor-grab text-[var(--faint)]" />}
              {r.open === null
                ? <span className="size-5 shrink-0" />
                : <button type="button" tabIndex={-1} aria-label={r.open ? `Collapse ${r.field.name}` : `Expand ${r.field.name}`} onClick={(e) => { e.stopPropagation(); toggle(r.key, !r.open); }}
                  className="flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)]">{r.open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</button>}
              <span className="flex size-5 shrink-0 items-center justify-center text-[var(--muted)] [&_svg]:size-4" title={TYPE_META[r.field.type].label}>{TYPE_META[r.field.type].icon}</span>
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-1">
                  <span className={cx("truncate font-medium", !r.field.name && "text-[var(--faint)]")}>{r.field.name || "(no name)"}</span>
                  {r.field.required && <span className="text-[var(--err)]" title="Required" aria-label="required">*</span>}
                </span>
                <span className="block truncate text-[11px] leading-4 text-[var(--muted)]">{fieldSummary(r.field)}{r.field.rules.length > 0 && ` · ${r.field.rules.length} ${r.field.rules.length === 1 ? "rule" : "rules"}`}</span>
              </span>
              {found && <CircleAlert size={14} className={cx("shrink-0", err ? "text-[var(--err)]" : "text-[var(--warn)]")} aria-label={err ? "Has errors" : "Has warnings"} />}
              {!readOnly && (
                <span className="flex shrink-0 items-center opacity-0 focus-within:opacity-100 group-hover:opacity-100" onClick={(e) => e.stopPropagation()}>
                  <IconButton size="sm" label={`Move ${r.field.name || "field"} up`} icon={<ArrowUp />} disabled={index === 0} tabIndex={-1} onClick={() => move(r.path, index - 1)} />
                  <IconButton size="sm" label={`Move ${r.field.name || "field"} down`} icon={<ArrowDown />} disabled={index === siblings - 1} tabIndex={-1} onClick={() => move(r.path, index + 1)} />
                  {canNest && <IconButton size="sm" label={`Add a ${r.field.type === "object" ? "property" : "column"} to ${r.field.name || "field"}`} icon={<ListTree />} tabIndex={-1} onClick={() => onAdd(r.path)} />}
                  <IconButton size="sm" label={`Duplicate ${r.field.name || "field"}`} icon={<CopyPlus />} tabIndex={-1} onClick={() => duplicate(r.path)} />
                  <IconButton size="sm" label={`Delete ${r.field.name || "field"}`} icon={<Trash2 />} tabIndex={-1} onClick={() => remove(r.path)} />
                </span>
              )}
            </div>
          );
        })}
      </div>
      {!readOnly && <Button icon={<Plus />} onClick={() => onAdd([])} className="self-start">Add field</Button>}
      <p className="text-[11px] leading-4 text-[var(--muted)]">
        Arrows move between fields, <Kbd>Alt</Kbd> + <Kbd>Up</Kbd> or <Kbd>Down</Kbd> reorders, <Kbd>Delete</Kbd> removes. Drag a row onto a sibling to reorder.
      </p>
    </div>
  );
}
