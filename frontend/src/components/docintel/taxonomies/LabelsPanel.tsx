// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { ArrowDown, ArrowUp, ChevronsDownUp, ChevronsUpDown, CornerDownRight, IndentDecrease, IndentIncrease, ListPlus, Pencil, Plus, Tags, Trash2 } from "lucide-react";
import { Button, EmptyState, IconButton, toast } from "@/components/shell";
import { ConfirmDialog } from "@/components/ml/ui";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { newLabel } from "../starters";
import type { LabelSpec, Taxonomy } from "../types";
import { Card, Kbd } from "../ui";
import { LabelInspector } from "./LabelInspector";
import { LabelTree, type MoveKind } from "./LabelTree";
import {
  MAX_DEPTH, NAME_SEP, collectIssues, countLeaves, fullPath, getNode, indent, insertAt, leafTotal, listAt, moveDown, moveTo, moveUp, nameKey, outdent, pathKey, removeAt, uniqueName, updateAt,
  type Moved, type NodePath, type Place,
} from "./tree";

function groupKeys(labels: LabelSpec[], names: string[] = []): string[] {
  return labels.flatMap((n) => (n.children.length > 0 ? [[...names, n.name].join(NAME_SEP), ...groupKeys(n.children, [...names, n.name])] : []));
}

/** After a rename, the collapsed state of the group and everything below it follows the new name. */
function renameKeys(keys: ReadonlySet<string>, from: string, to: string): Set<string> {
  return new Set([...keys].map((k) => (k === from || k.startsWith(from + NAME_SEP) ? to + k.slice(from.length) : k)));
}

/** The Labels section of the editor: the tree with its toolbar, and the inspector of the selected label. */
export function LabelsPanel({ ctx, selected, onSelect, collapsed, onCollapsed }: {
  ctx: ConfigCtx<Taxonomy>;
  selected: NodePath | null;
  onSelect: (p: NodePath | null) => void;
  collapsed: ReadonlySet<string>;
  onCollapsed: (next: Set<string>) => void;
}) {
  const { body, setBody, readOnly } = ctx;
  const labels = body.labels;
  const [renaming, setRenaming] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<NodePath | null>(null);
  const issues = useMemo(() => collectIssues(labels), [labels]);
  const node = selected ? getNode(labels, selected) : null;
  const current = node ? selected : null;
  const moves = useMemo(() => (current ? { up: moveUp(labels, current), down: moveDown(labels, current), indent: indent(labels, current), outdent: outdent(labels, current) } : null), [labels, current]);
  const leaves = leafTotal(labels);

  const setLabels = (next: LabelSpec[]) => setBody((b) => ({ ...b, labels: next }));
  const toggle = (key: string, open: boolean) => {
    const next = new Set(collapsed);
    if (open) next.delete(key); else next.add(key);
    onCollapsed(next);
  };

  function add(kind: "root" | "sibling" | "child") {
    const parent: NodePath = kind === "child" && current ? current : kind === "sibling" && current ? current.slice(0, -1) : [];
    if (parent.length >= MAX_DEPTH) { toast.warning(`Labels can be nested ${MAX_DEPTH} levels deep at most.`); return; }
    const list = listAt(labels, parent) ?? [];
    const index = kind === "sibling" && current ? current[current.length - 1] + 1 : list.length;
    setLabels(insertAt(labels, parent, index, newLabel(uniqueName(list, "new_label"))));
    if (kind === "child" && current) { const open = new Set(collapsed); open.delete(nameKey(labels, current)); onCollapsed(open); }
    const path = [...parent, index];
    onSelect(path);
    setRenaming(pathKey(path));
  }

  function rename(path: NodePath, name: string) {
    const next = updateAt(labels, path, { name });
    setLabels(next);
    const from = nameKey(labels, path), to = nameKey(next, path);
    if (from !== to) onCollapsed(renameKeys(collapsed, from, to));
  }

  function commitRename(path: NodePath, name: string) {
    setRenaming(null);
    const trimmed = name.trim();
    if (trimmed && trimmed !== getNode(labels, path)?.name) rename(path, trimmed);
  }

  function applyMoved(result: Moved) {
    setLabels(result.labels);
    onSelect(result.path);
    if (result.path.length > 1) { const open = new Set(collapsed); open.delete(nameKey(result.labels, result.path.slice(0, -1))); onCollapsed(open); }
  }

  function move(kind: MoveKind) {
    const result = moves?.[kind];
    if (result) applyMoved(result);
  }

  function dropOn(from: NodePath, target: NodePath, place: Place) {
    const result = moveTo(labels, from, target, place);
    if (result) applyMoved(result);
    else toast.warning("That move is not possible", { description: `A label cannot go inside itself or deeper than ${MAX_DEPTH} levels.` });
  }

  function remove(path: NodePath) {
    const next = removeAt(labels, path);
    const parent = path.slice(0, -1);
    const siblings = listAt(next, parent) ?? [];
    setLabels(next);
    onSelect(siblings.length > 0 ? [...parent, Math.min(path[path.length - 1], siblings.length - 1)] : parent.length > 0 ? parent : null);
    toast.success(`Removed ${fullPath(labels, path)}`, { description: "Use Discard to bring back everything since the last saved version." });
  }

  function requestDelete(path: NodePath) {
    const n = getNode(labels, path);
    if (!n) return;
    if (n.children.length > 0 || n.examples.length > 0) setConfirm(path); else remove(path);
  }

  const doomed = confirm ? getNode(labels, confirm) : null;
  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1.1fr)_minmax(340px,1fr)]">
      <Card title="Labels" icon={<Tags />} hue="cyan"
        hint={`${leaves} ${leaves === 1 ? "label" : "labels"} can be assigned to a document. Groups with sub-labels organize the tree and are never a result themselves.`}
        actions={labels.length > 0 ? (
          <>
            <IconButton label="Expand all groups" icon={<ChevronsUpDown />} onClick={() => onCollapsed(new Set())} />
            <IconButton label="Collapse all groups" icon={<ChevronsDownUp />} onClick={() => onCollapsed(new Set(groupKeys(labels)))} />
          </>
        ) : undefined}>
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5" role="toolbar" aria-label="Label actions">
            <div className="flex flex-wrap items-center gap-1.5">
              <Button icon={<Plus />} disabled={readOnly} onClick={() => add(current ? "sibling" : "root")}>{current ? "Add label" : "Add top-level label"}</Button>
              <Button icon={<CornerDownRight />} disabled={readOnly || !current || (current?.length ?? 0) >= MAX_DEPTH} onClick={() => add("child")}>Add sub-label</Button>
              {current && current.length > 1 && <Button variant="ghost" icon={<ListPlus />} disabled={readOnly} onClick={() => add("root")}>Add top-level</Button>}
            </div>
            <div className="flex items-center gap-0.5">
              <IconButton label="Move up (Alt+Up)" icon={<ArrowUp />} disabled={readOnly || !moves?.up} onClick={() => move("up")} />
              <IconButton label="Move down (Alt+Down)" icon={<ArrowDown />} disabled={readOnly || !moves?.down} onClick={() => move("down")} />
              <IconButton label="Move into the label above (Alt+Right)" icon={<IndentIncrease />} disabled={readOnly || !moves?.indent} onClick={() => move("indent")} />
              <IconButton label="Move out of its group (Alt+Left)" icon={<IndentDecrease />} disabled={readOnly || !moves?.outdent} onClick={() => move("outdent")} />
              <span className="mx-1 h-5 w-px bg-[var(--line)]" aria-hidden />
              <IconButton label="Rename (F2)" icon={<Pencil />} disabled={readOnly || !current} onClick={() => current && setRenaming(pathKey(current))} />
              <IconButton label="Delete (Delete key)" icon={<Trash2 />} disabled={readOnly || !current} onClick={() => current && requestDelete(current)} />
            </div>
          </div>
          {labels.length === 0 ? (
            <EmptyState compact art="list" title="No labels yet" description="A taxonomy needs at least one label. Add labels one by one, or import them from a CSV file."
              action={<Button variant="primary" icon={<Plus />} disabled={readOnly} onClick={() => add("root")}>Add the first label</Button>} />
          ) : (
            <div className="max-h-[calc(100vh-430px)] min-h-[260px] overflow-auto rounded-lg border border-[var(--line)] p-1.5">
              <LabelTree labels={labels} selected={current} collapsed={collapsed} issues={issues} readOnly={readOnly} renaming={renaming}
                onSelect={onSelect} onToggle={toggle} onRenameStart={(p) => setRenaming(pathKey(p))} onRenameCommit={commitRename} onRenameCancel={() => setRenaming(null)}
                onMove={move} onMoveTo={dropOn} onDelete={requestDelete} />
            </div>
          )}
          <p className="text-[12px] leading-5 text-[var(--muted)]">
            <Kbd>↑</Kbd> <Kbd>↓</Kbd> select, <Kbd>→</Kbd> <Kbd>←</Kbd> open and close, <Kbd>Enter</Kbd> rename, <Kbd>Del</Kbd> remove, <Kbd>Alt</Kbd> + arrows move the label. Rows can also be dragged: drop on the top or bottom edge of a row to place the label next to it, in the middle to put it inside.
          </p>
        </div>
      </Card>
      <Card title={node ? node.name || "Unnamed label" : "Label details"} hint={node ? "What the model reads about this label." : undefined} className="self-start xl:sticky xl:top-4">
        <LabelInspector node={node} fullPath={current ? fullPath(labels, current) : ""} issues={current ? issues.get(pathKey(current)) ?? [] : []} readOnly={readOnly}
          onRename={(name) => current && rename(current, name)} onPatch={(patch) => current && setLabels(updateAt(labels, current, patch))} />
      </Card>
      {confirm && doomed && (
        <ConfirmDialog title="Delete label" confirmLabel="Delete"
          message={<>
            Delete <strong>{fullPath(labels, confirm)}</strong>
            {doomed.children.length > 0 ? <> and the {countLeaves(doomed)} {countLeaves(doomed) === 1 ? "label" : "labels"} below it</> : null}?
            {" "}Reviewed examples stored under {doomed.children.length > 0 ? "these paths" : "this path"} stay in the training data but are ignored until a label with that path exists again.
          </>}
          onCancel={() => setConfirm(null)}
          onConfirm={async () => { remove(confirm); setConfirm(null); }} />
      )}
    </div>
  );
}
