// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { SearchInput, cx } from "@/components/shell";
import { fileIcon } from "./fileKit";
import { GIT_ID, USERS_ID, type FolderRow } from "./filesApi";

/** Ids of `id` and every folder below it. */
export function subtree(tree: FolderRow[], id: string): Set<string> {
  const out = new Set([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const f of tree) if (f.parent_id && out.has(f.parent_id) && !out.has(f.id)) { out.add(f.id); grew = true; }
  }
  return out;
}

function folderPath(tree: FolderRow[], id: string): string {
  const byId = new Map(tree.map((f) => [f.id, f]));
  const names: string[] = [];
  for (let cur = byId.get(id); cur; cur = cur.parent_id ? byId.get(cur.parent_id) : undefined) names.unshift(cur.name);
  return "/" + names.join("/");
}

function ancestors(tree: FolderRow[], id: string): string[] {
  const byId = new Map(tree.map((f) => [f.id, f]));
  const out: string[] = [];
  for (let cur = byId.get(id)?.parent_id; cur; cur = byId.get(cur)?.parent_id) out.push(cur);
  return out;
}

/** Folder tree with a search box. `blocked` folders (for example the subtree of a folder being moved) are left out. */
export function FolderPicker({ tree, value, onChange, blocked, current }: {
  tree: FolderRow[]; value: string; onChange: (id: string) => void; blocked?: Set<string>; current?: string | null;
}) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set(ancestors(tree, value)));
  const [query, setQuery] = useState("");
  const visible = (f: FolderRow) => !blocked?.has(f.id);
  const pickable = (f: FolderRow) => f.id !== GIT_ID && f.id !== USERS_ID;
  const toggle = (id: string) => setExpanded((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const q = query.trim().toLowerCase();
  const matches = q
    ? tree.filter((f) => visible(f) && pickable(f) && folderPath(tree, f.id).toLowerCase().includes(q)).sort((a, b) => folderPath(tree, a.id).localeCompare(folderPath(tree, b.id)))
    : [];

  const row = (f: FolderRow, depth: number, label: ReactNode, expandable: boolean) => (
    <div key={f.id} role="treeitem" aria-selected={value === f.id} aria-expanded={expandable ? expanded.has(f.id) : undefined}
      className={cx("flex h-8 cursor-pointer items-center gap-1 pr-2 hover:bg-[var(--hover)]", value === f.id && "bg-[var(--selected)]")} style={{ paddingLeft: 4 + depth * 16 }}
      onClick={() => (pickable(f) ? onChange(f.id) : expandable && toggle(f.id))} onDoubleClick={() => expandable && toggle(f.id)}>
      <button type="button" tabIndex={-1} aria-label={expanded.has(f.id) ? "Collapse" : "Expand"} onClick={(e) => { e.stopPropagation(); toggle(f.id); }}
        className={cx("flex size-5 items-center justify-center text-[var(--muted)]", !expandable && "invisible")}>
        {expanded.has(f.id) ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
      </button>
      {fileIcon("folder")}
      <span className="truncate">{label}</span>
      {current === f.id && <span className="ml-auto shrink-0 text-[12px] text-[var(--muted)]">current</span>}
    </div>
  );

  const branch = (parent: string | null, depth: number): ReactNode[] =>
    tree.filter((f) => f.parent_id === parent && visible(f)).flatMap((f) => [
      row(f, depth, f.name, tree.some((c) => c.parent_id === f.id && visible(c))),
      ...(expanded.has(f.id) ? branch(f.id, depth + 1) : []),
    ]);

  return (
    <div className="flex flex-col gap-2">
      <SearchInput value={query} onValueChange={setQuery} placeholder="Search folders" wrapperClassName="w-full" />
      <div role="tree" aria-label="Destination folder" className="h-[280px] overflow-auto rounded border border-[var(--border)] py-1">
        {q ? matches.map((f) => row(f, 0, folderPath(tree, f.id), false)) : branch(null, 0)}
        {q && matches.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No folders match</div>}
      </div>
    </div>
  );
}
