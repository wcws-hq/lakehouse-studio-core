// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useId, useMemo, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { ChevronRight, CircleAlert, Folder, FolderOpen, Tag } from "lucide-react";
import { cx } from "@/components/shell";
import type { LabelSpec } from "../types";
import { NAME_SEP, countLeaves, fullPath, pathKey, type NodePath, type Place } from "./tree";

export type MoveKind = "up" | "down" | "indent" | "outdent";

type Row = { path: NodePath; node: LabelSpec; depth: number; key: string; nameKey: string; expanded: boolean; posInSet: number; setSize: number };

function visibleRows(labels: LabelSpec[], collapsed: ReadonlySet<string>): Row[] {
  const out: Row[] = [];
  const walk = (list: LabelSpec[], parent: NodePath, names: string[]) => {
    list.forEach((node, i) => {
      const path = [...parent, i];
      const nk = [...names, node.name].join(NAME_SEP);
      const expanded = node.children.length > 0 && !collapsed.has(nk);
      out.push({ path, node, depth: path.length - 1, key: pathKey(path), nameKey: nk, expanded, posInSet: i + 1, setSize: list.length });
      if (expanded) walk(node.children, path, [...names, node.name]);
    });
  };
  walk(labels, [], []);
  return out;
}

const isWithin = (outer: NodePath, inner: NodePath) => outer.length <= inner.length && outer.every((v, i) => inner[i] === v);

/**
 * The label hierarchy as an ARIA tree. Click or arrow keys select, Right and Left expand and collapse, Enter or F2 renames, Delete removes,
 * Alt with the arrow keys moves the label up, down, into the label above (right) or out of its parent (left). Rows can also be dragged:
 * the top quarter of a row drops before it, the bottom quarter after it, the middle inside it.
 */
export function LabelTree({ labels, selected, collapsed, issues, readOnly, renaming, onSelect, onToggle, onRenameStart, onRenameCommit, onRenameCancel, onMove, onMoveTo, onDelete }: {
  labels: LabelSpec[];
  selected: NodePath | null;
  collapsed: ReadonlySet<string>;
  issues: ReadonlyMap<string, string[]>;
  readOnly: boolean;
  renaming: string | null;
  onSelect: (p: NodePath) => void;
  /** Open or close the group with this name key. */
  onToggle: (nameKey: string, open: boolean) => void;
  onRenameStart: (p: NodePath) => void;
  onRenameCommit: (p: NodePath, name: string) => void;
  onRenameCancel: () => void;
  onMove: (kind: MoveKind) => void;
  onMoveTo: (from: NodePath, target: NodePath, place: Place) => void;
  onDelete: (p: NodePath) => void;
}) {
  const uid = useId();
  const rows = useMemo(() => visibleRows(labels, collapsed), [labels, collapsed]);
  const selectedKey = selected ? pathKey(selected) : null;
  const at = rows.findIndex((r) => r.key === selectedKey);
  const [dragFrom, setDragFrom] = useState<NodePath | null>(null);
  const [drop, setDrop] = useState<{ key: string; place: Place } | null>(null);
  const tree = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (selectedKey) tree.current?.querySelector(`[id="${uid}-${selectedKey}"]`)?.scrollIntoView({ block: "nearest" });
  }, [selectedKey, uid]);

  const keys = (e: KeyboardEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest("input, textarea") || e.ctrlKey || e.metaKey) return;
    const row = at >= 0 ? rows[at] : null;
    const go = (r: Row | undefined) => { if (r) onSelect(r.path); };
    if (e.altKey && e.key === "ArrowUp") { if (!readOnly && row) { e.preventDefault(); onMove("up"); } return; }
    if (e.altKey && e.key === "ArrowDown") { if (!readOnly && row) { e.preventDefault(); onMove("down"); } return; }
    if (e.altKey && e.key === "ArrowRight") { if (!readOnly && row) { e.preventDefault(); onMove("indent"); } return; }
    if (e.altKey && e.key === "ArrowLeft") { if (!readOnly && row) { e.preventDefault(); onMove("outdent"); } return; }
    if (e.altKey) return;
    if (e.key === "ArrowDown") { e.preventDefault(); go(rows[at < 0 ? 0 : Math.min(rows.length - 1, at + 1)]); }
    else if (e.key === "ArrowUp") { e.preventDefault(); go(rows[at < 0 ? 0 : Math.max(0, at - 1)]); }
    else if (e.key === "Home") { e.preventDefault(); go(rows[0]); }
    else if (e.key === "End") { e.preventDefault(); go(rows[rows.length - 1]); }
    else if (e.key === "ArrowRight" && row && row.node.children.length > 0) {
      e.preventDefault();
      if (!row.expanded) onToggle(row.nameKey, true); else go(rows[at + 1]);
    } else if (e.key === "ArrowLeft" && row) {
      e.preventDefault();
      if (row.expanded) onToggle(row.nameKey, false);
      else if (row.path.length > 1) onSelect(row.path.slice(0, -1));
    } else if ((e.key === "F2" || e.key === "Enter") && row && !readOnly) { e.preventDefault(); onRenameStart(row.path); }
    else if (e.key === "Delete" && row && !readOnly) { e.preventDefault(); onDelete(row.path); }
  };

  const zoneOf = (e: DragEvent<HTMLElement>): Place => {
    const box = e.currentTarget.getBoundingClientRect();
    const y = (e.clientY - box.top) / Math.max(1, box.height);
    return y < 0.25 ? "before" : y > 0.75 ? "after" : "inside";
  };

  if (rows.length === 0) return null;
  return (
    <div ref={tree} role="tree" aria-label="Labels" tabIndex={0} aria-activedescendant={selectedKey ? `${uid}-${selectedKey}` : undefined} onKeyDown={keys}
      className="rounded-lg outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)]">
      {rows.map((r) => {
        const isSel = r.key === selectedKey;
        const problems = issues.get(r.key);
        const hasKids = r.node.children.length > 0;
        const dropHere = drop?.key === r.key ? drop.place : null;
        const editing = renaming === r.key;
        const leaves = countLeaves(r.node);
        return (
          <div key={r.key} id={`${uid}-${r.key}`} role="treeitem" aria-level={r.depth + 1} aria-posinset={r.posInSet} aria-setsize={r.setSize} aria-selected={isSel}
            aria-expanded={hasKids ? r.expanded : undefined} title={fullPath(labels, r.path)}
            draggable={!readOnly && !editing}
            onDragStart={(e) => { setDragFrom(r.path); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", fullPath(labels, r.path)); }}
            onDragEnd={() => { setDragFrom(null); setDrop(null); }}
            onDragOver={(e) => {
              if (!dragFrom || isWithin(dragFrom, r.path)) return;
              e.preventDefault();
              e.dataTransfer.dropEffect = "move";
              const place = zoneOf(e);
              if (drop?.key !== r.key || drop.place !== place) setDrop({ key: r.key, place });
            }}
            onDrop={(e) => {
              if (!dragFrom || isWithin(dragFrom, r.path)) return;
              e.preventDefault();
              onMoveTo(dragFrom, r.path, zoneOf(e));
              setDragFrom(null);
              setDrop(null);
            }}
            onClick={() => onSelect(r.path)}
            onDoubleClick={() => { if (!readOnly) onRenameStart(r.path); }}
            style={{ paddingLeft: 6 + r.depth * 20 }}
            className={cx("flex min-h-8 cursor-pointer items-center gap-1.5 rounded-md py-1 pr-2",
              isSel ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)]",
              dropHere === "before" && "shadow-[inset_0_2px_0_var(--accent)]", dropHere === "after" && "shadow-[inset_0_-2px_0_var(--accent)]",
              dropHere === "inside" && "bg-[var(--accent-bg)] shadow-[inset_0_0_0_1px_var(--accent-line)]",
              dragFrom && isWithin(dragFrom, r.path) && "opacity-50")}>
            {hasKids ? (
              <button type="button" tabIndex={-1} aria-label={r.expanded ? `Collapse ${r.node.name}` : `Expand ${r.node.name}`}
                onMouseDown={(e) => e.preventDefault()} onClick={(e) => { e.stopPropagation(); onToggle(r.nameKey, !r.expanded); }}
                className="flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]">
                <ChevronRight size={14} className={cx("transition-transform", r.expanded && "rotate-90")} />
              </button>
            ) : <span className="size-5 shrink-0" aria-hidden />}
            <span className={cx("shrink-0", hasKids ? "text-[var(--accent-3)]" : "text-[var(--muted)]")} aria-hidden>
              {hasKids ? (r.expanded ? <FolderOpen size={15} /> : <Folder size={15} />) : <Tag size={14} />}
            </span>
            {editing ? (
              <RenameInput initial={r.node.name}
                onCommit={(name, viaKey) => { onRenameCommit(r.path, name); if (viaKey) tree.current?.focus(); }}
                onCancel={() => { onRenameCancel(); tree.current?.focus(); }} />
            ) : (
              <span className={cx("min-w-0 flex-1 truncate", !r.node.name.trim() && "italic text-[var(--faint)]")}>{r.node.name.trim() ? r.node.name : "unnamed"}</span>
            )}
            {!editing && (
              <span className="ml-auto flex shrink-0 items-center gap-2 text-[12px] text-[var(--muted)]">
                {problems && <span role="img" aria-label={problems.join(" ")} title={problems.join(" ")} className="text-[var(--err)]"><CircleAlert size={14} /></span>}
                {hasKids ? <span>{leaves} {leaves === 1 ? "label" : "labels"}</span>
                  : r.node.examples.length > 0 ? <span>{r.node.examples.length} {r.node.examples.length === 1 ? "example" : "examples"}</span> : <span className="text-[var(--faint)]">no examples</span>}
              </span>
            )}
          </div>
        );
      })}
    </div>
  );
}

/** Inline name editor of a row: Enter or leaving the field keeps the name, Escape drops the change. */
function RenameInput({ initial, onCommit, onCancel }: { initial: string; onCommit: (name: string, viaKey: boolean) => void; onCancel: () => void }) {
  const [value, setValue] = useState(initial);
  const done = useRef(false);
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { ref.current?.focus(); ref.current?.select(); }, []);
  const finish = (commit: boolean, viaKey: boolean) => {
    if (done.current) return;
    done.current = true;
    if (commit) onCommit(value, viaKey); else onCancel();
  };
  return (
    <input ref={ref} value={value} aria-label="Label name" maxLength={120} onChange={(e) => setValue(e.target.value)} onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); finish(true, true); }
        else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(false, true); }
      }}
      onBlur={() => finish(true, false)}
      className="h-6 min-w-0 flex-1 rounded border border-[var(--accent)] bg-[var(--surface-2)] px-1.5 text-[13px] shadow-[0_0_0_3px_var(--ring)] outline-none" />
  );
}
