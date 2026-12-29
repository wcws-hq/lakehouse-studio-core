// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type KeyboardEvent } from "react";
import { Box, Braces, Camera, ChevronDown, ChevronRight, Database, FlaskConical, Folder, FolderOpen, FoldVertical, Play, Sprout, type LucideIcon } from "lucide-react";
import { IconButton, SearchInput, StatusDot, cx, hueColor } from "@/components/shell";
import { statusOf } from "@/components/jobs/ui";
import { TYPE_HUE, runPreset, type Resource, type ResourceType } from "./types";

const ICON: Record<ResourceType, LucideIcon> = { model: Box, seed: Sprout, snapshot: Camera, source: Database, test: FlaskConical, macro: Braces };
const ICON_TITLE: Record<ResourceType, string> = { model: "Model", seed: "Seed", snapshot: "Snapshot", source: "Source", test: "Test", macro: "Macro" };

type Dir = { kind: "dir"; name: string; path: string; children: Entry[] };
type File = { kind: "file"; r: Resource };
type Entry = Dir | File;

/** Where a resource sits in the tree. Files follow the project's own folders; sources group by source name and generic tests by the resource they check. */
function segmentsOf(r: Resource): string[] {
  if (r.resource_type === "source") return ["sources", r.name.split(".")[0]];
  if (r.resource_type === "test") return r.test_type === "generic" ? ["tests", "generic", r.attached_node?.name ?? "project"] : (r.path ?? "tests").split("/").slice(0, -1);
  return (r.path ?? "").split("/").slice(0, -1);
}

function build(resources: Resource[]): Dir {
  const root: Dir = { kind: "dir", name: "", path: "", children: [] };
  for (const r of resources) {
    let dir = root;
    for (const seg of segmentsOf(r)) {
      const path = `${dir.path}/${seg}`;
      let next = dir.children.find((c): c is Dir => c.kind === "dir" && c.name === seg);
      if (!next) { next = { kind: "dir", name: seg, path, children: [] }; dir.children.push(next); }
      dir = next;
    }
    dir.children.push({ kind: "file", r });
  }
  const sort = (d: Dir) => {
    d.children.sort((a, b) => (a.kind === b.kind ? (a.kind === "dir" ? a.name.localeCompare((b as Dir).name) : a.r.name.localeCompare((b as File).r.name)) : a.kind === "dir" ? -1 : 1));
    for (const c of d.children) if (c.kind === "dir") sort(c);
  };
  sort(root);
  const rank = (e: Entry) => { const i = e.kind === "dir" ? TOP.indexOf(e.name) : -1; return i < 0 ? TOP.length : i; };
  root.children.sort((a, b) => rank(a) - rank(b));
  return root;
}

const TOP = ["models", "seeds", "snapshots", "sources", "tests", "macros"];

type Row = { key: string; depth: number; entry: Entry };

/** Project explorer: the dbt project as a folder tree with search, type icons, status dots, keyboard navigation and a run button on each runnable file. */
export function ResourceTree({ resources, types, selected, onSelect, showStatus, onRun, title = "Project", className }: {
  resources: Resource[]; types: ResourceType[]; selected: string | null; onSelect: (uid: string) => void; showStatus: boolean;
  onRun?: (r: Resource) => void; title?: string; className?: string;
}) {
  const [q, setQ] = useState("");
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const [focus, setFocus] = useState<string | null>(null);
  const needle = q.trim().toLowerCase();

  const tree = useMemo(() => build(resources.filter((r) => types.includes(r.resource_type) && (!needle || r.name.toLowerCase().includes(needle) || (r.path ?? "").toLowerCase().includes(needle) || r.description.toLowerCase().includes(needle)))), [resources, types, needle]);
  const rows = useMemo(() => {
    const out: Row[] = [];
    const walk = (d: Dir, depth: number) => {
      for (const e of d.children) {
        out.push({ key: e.kind === "dir" ? `d:${e.path}` : e.r.unique_id, depth, entry: e });
        if (e.kind === "dir" && (needle || !closed.has(e.path))) walk(e, depth + 1);
      }
    };
    walk(tree, 0);
    return out;
  }, [tree, closed, needle]);

  const toggle = (path: string) => setClosed((c) => { const n = new Set(c); if (n.has(path)) n.delete(path); else n.add(path); return n; });
  const active = focus ?? (selected && rows.some((r) => r.key === selected) ? selected : null);
  const move = (d: number) => {
    const i = rows.findIndex((r) => r.key === active);
    const next = rows[Math.max(0, Math.min(rows.length - 1, i < 0 ? 0 : i + d))];
    if (next) setFocus(next.key);
  };
  function onKey(e: KeyboardEvent<HTMLDivElement>) {
    if (e.target instanceof HTMLInputElement) return;
    const row = rows.find((r) => r.key === active);
    if (e.key === "ArrowDown") { e.preventDefault(); move(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); move(-1); }
    else if (e.key === "ArrowRight" && row?.entry.kind === "dir") { e.preventDefault(); if (closed.has(row.entry.path)) toggle(row.entry.path); else move(1); }
    else if (e.key === "ArrowLeft" && row?.entry.kind === "dir" && !closed.has(row.entry.path)) { e.preventDefault(); toggle(row.entry.path); }
    else if (e.key === "Enter" && row) { e.preventDefault(); if (row.entry.kind === "dir") toggle(row.entry.path); else onSelect(row.entry.r.unique_id); }
  }
  const allDirs = useMemo(() => { const out: string[] = []; const walk = (d: Dir) => d.children.forEach((c) => { if (c.kind === "dir") { out.push(c.path); walk(c); } }); walk(build(resources.filter((r) => types.includes(r.resource_type))));  return out; }, [resources, types]);

  return (
    <aside className={cx("flex h-full w-[300px] shrink-0 flex-col border-r border-[var(--divider)]", className)} aria-label={title}>
      <div className="flex h-10 shrink-0 items-center justify-between pl-3 pr-2">
        <h2 className="text-[13px] font-semibold">{title}</h2>
        <IconButton size="sm" label="Collapse all folders" icon={<FoldVertical />} onClick={() => setClosed(new Set(allDirs))} />
      </div>
      <div className="px-3 pb-2"><SearchInput value={q} onValueChange={setQ} placeholder="Search files and resources" wrapperClassName="w-full" aria-label="Search resources" /></div>
      <div role="tree" tabIndex={0} onKeyDown={onKey} className="min-h-0 flex-1 overflow-auto px-1 pb-3 outline-none">
        {rows.map(({ key, depth, entry }) => {
          const pad = 8 + depth * 14;
          if (entry.kind === "dir") {
            const open = needle !== "" || !closed.has(entry.path);
            return (
              <div key={key} role="treeitem" aria-expanded={open} aria-selected={false} onClick={() => { setFocus(key); toggle(entry.path); }}
                className={cx("flex h-7 cursor-pointer items-center gap-1.5 rounded pr-2 hover:bg-[var(--hover)]", active === key && "bg-[var(--hover)]")} style={{ paddingLeft: pad }}>
                {open ? <ChevronDown size={14} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={14} className="shrink-0 text-[var(--muted)]" />}
                {open ? <FolderOpen size={14} className="shrink-0 text-[var(--muted)]" /> : <Folder size={14} className="shrink-0 text-[var(--muted)]" />}
                <span className="truncate">{entry.name}</span>
              </div>
            );
          }
          const r = entry.r;
          const Icon = ICON[r.resource_type];
          const runnable = onRun && runPreset(r);
          const status = r.last_result?.status;
          return (
            <div key={key} role="treeitem" aria-selected={selected === r.unique_id} title={`${ICON_TITLE[r.resource_type]}: ${r.name}${r.path ? ` (${r.path})` : ""}`}
              onClick={() => { setFocus(null); onSelect(r.unique_id); }}
              className={cx("group flex h-7 cursor-pointer items-center gap-1.5 rounded pr-1", selected === r.unique_id ? "bg-[var(--selected)] text-[var(--accent-text)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)]", active === key && selected !== r.unique_id && "bg-[var(--hover)]")} style={{ paddingLeft: pad + 16 }}>
              <Icon size={14} className="shrink-0" style={{ color: hueColor(TYPE_HUE[r.resource_type]) }} />
              <span className="mono min-w-0 flex-1 truncate">{r.name}</span>
              {runnable && (
                <button type="button" aria-label={`Run ${r.name}`} title={`Run ${r.name}`} onClick={(e) => { e.stopPropagation(); onRun(r); }}
                  className="flex size-5 shrink-0 items-center justify-center rounded text-[var(--muted)] opacity-0 hover:bg-[var(--hover)] hover:text-[var(--text)] focus-visible:opacity-100 group-hover:opacity-100"><Play size={12} /></button>
              )}
              {showStatus && <StatusDot className="mr-1" tone={status ? statusOf(status).tone : "neutral"} title={status ?? "Not run yet"} />}
            </div>
          );
        })}
        {rows.length === 0 && <div className="px-3 py-4 text-[var(--muted)]">{needle ? "Nothing matches your search." : "This project has no resources."}</div>}
      </div>
    </aside>
  );
}
