// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, Folder, FolderPlus } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, Field, IconButton, Input, SearchInput, cx, toast } from "@/components/shell";
import { ErrorBanner, errorMessage } from "./ui";
import type { TreeFolder } from "./types";
import { GIT_ID, HOME_ID, USERS_ID, ancestorIds, folderPath, jsonInit, subtreeIds, type BrowserNode } from "./BrowserShared";

export function NameDialog({ title, initial = "", action, onClose, onSubmit }: {
  title: string; initial?: string; action: string; onClose: () => void; onSubmit: (name: string) => Promise<void>;
}) {
  const [name, setName] = useState(initial);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    setErr(null);
    try { await onSubmit(name.trim()); } catch (e) { setErr(errorMessage(e)); setBusy(false); }
  };
  return (
    <Dialog title={title} onClose={onClose} width={520} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!name.trim()} onClick={submit}>{action}</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Field label="Name" error={err}>
          <Input value={name} invalid={err !== null} onChange={(e) => setName(e.target.value)} onFocus={(e) => e.target.select()} aria-label="Name" wrapperClassName="w-full"
            onKeyDown={(e) => { if (e.key === "Enter" && name.trim() && !busy) submit(); }} />
        </Field>
      </div>
    </Dialog>
  );
}

export function ConfirmDialog({ title, children, action, danger, onClose, onConfirm }: {
  title: string; children: ReactNode; action: string; danger?: boolean; onClose: () => void; onConfirm: () => void;
}) {
  return (
    <Dialog title={title} onClose={onClose} width={440} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant={danger ? "danger" : "primary"} onClick={() => { onClose(); onConfirm(); }}>{action}</Button>
    </>}>
      <p>{children}</p>
    </Dialog>
  );
}

/** Folder picker. Folders that would swallow a moved folder are left out; roots are always offered, except Users and Git folders, which only hold other folders. */
export function MoveDialog({ nodes, tree, onClose, onMove, onFolderCreated }: {
  nodes: BrowserNode[]; tree: TreeFolder[]; onClose: () => void; onMove: (parentId: string) => Promise<void>; onFolderCreated: () => Promise<void>;
}) {
  const blocked = useMemo(() => {
    const out = new Set<string>();
    for (const n of nodes) if (n.kind === "folder") for (const id of subtreeIds(tree, n.id)) out.add(id);
    return out;
  }, [tree, nodes]);
  const currentParents = new Set(nodes.map((n) => n.parent_id));
  const start = nodes[0]?.parent_id ?? HOME_ID;
  const [target, setTarget] = useState<string>(start);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set(ancestorIds(tree, start)));
  const [query, setQuery] = useState("");
  const [adding, setAdding] = useState(false);
  const [newName, setNewName] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const toggle = (id: string) => setExpanded((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const q = query.trim().toLowerCase();
  const flat = q ? tree.filter((f) => f.id !== GIT_ID && f.id !== USERS_ID && !blocked.has(f.id) && folderPath(tree, f.id).toLowerCase().includes(q)).sort((a, b) => folderPath(tree, a.id).localeCompare(folderPath(tree, b.id))) : [];

  const createFolder = async () => {
    setBusy(true);
    setErr(null);
    try {
      const f = await api<BrowserNode>("/api/workspace/nodes", jsonInit("POST", { parent_id: target, name: newName.trim(), kind: "folder" }, true));
      toast.success(`Folder "${f.name}" created`);
      await onFolderCreated();
      setExpanded((s) => new Set(s).add(target));
      setTarget(f.id);
      setAdding(false);
      setNewName("");
    } catch (e) { setErr(errorMessage(e)); } finally { setBusy(false); }
  };

  const optionRow = (f: TreeFolder, depth: number, label: ReactNode, expandable: boolean) => (
    <div key={f.id} role="treeitem" aria-selected={target === f.id} aria-expanded={expandable ? expanded.has(f.id) : undefined}
      className={cx("flex h-8 cursor-pointer items-center gap-1 rounded-md pr-2 hover:bg-[var(--hover)]", target === f.id && "bg-[var(--selected)] text-[var(--accent-text)]")} style={{ paddingLeft: 4 + depth * 16 }}
      onClick={() => (f.id === GIT_ID || f.id === USERS_ID ? expandable && toggle(f.id) : setTarget(f.id))} onDoubleClick={() => expandable && toggle(f.id)}>
      <button type="button" tabIndex={-1} aria-label={expanded.has(f.id) ? "Collapse" : "Expand"} onClick={(e) => { e.stopPropagation(); toggle(f.id); }}
        className={`flex size-5 items-center justify-center text-[var(--muted)] ${expandable ? "" : "invisible"}`}>
        {expanded.has(f.id) ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
      </button>
      <Folder size={16} fill="currentColor" fillOpacity={0.35} strokeWidth={1.5} className="shrink-0 text-[var(--accent-5)]" />
      <span className="truncate">{label}</span>
      {currentParents.size === 1 && currentParents.has(f.id) && <Badge className="ml-auto shrink-0">Current</Badge>}
    </div>
  );

  const branch = (parent: string | null, depth: number): ReactNode[] =>
    tree.filter((f) => f.parent_id === parent && !blocked.has(f.id)).flatMap((f) => {
      const kids = tree.some((c) => c.parent_id === f.id && !blocked.has(c.id));
      return [optionRow(f, depth, f.name, kids), ...(expanded.has(f.id) ? branch(f.id, depth + 1) : [])];
    });

  const unchanged = (currentParents.size === 1 && currentParents.has(target)) || target === GIT_ID || target === USERS_ID;
  const title = nodes.length === 1 ? `Move "${nodes[0].name}"` : `Move ${nodes.length} items`;
  return (
    <Dialog title={title} onClose={onClose} width={640} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={unchanged} onClick={async () => {
        setBusy(true);
        setErr(null);
        try { await onMove(target); } catch (e) { setErr(errorMessage(e)); setBusy(false); }
      }}>Move</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <SearchInput value={query} onValueChange={setQuery} placeholder="Search folders" wrapperClassName="w-full" />
        <div className="flex items-center justify-between">
          <span className="font-semibold">Move to</span>
          <IconButton label="New folder here" icon={<FolderPlus />} size="sm" onClick={() => setAdding((a) => !a)} active={adding} />
        </div>
        {adding && (
          <div className="flex items-center gap-2">
            <Input autoFocus value={newName} onChange={(e) => setNewName(e.target.value)} placeholder={`Folder name in ${folderPath(tree, target)}`} aria-label="New folder name"
              wrapperClassName="flex-1" onKeyDown={(e) => { if (e.key === "Enter" && newName.trim() && !busy) createFolder(); }} />
            <Button loading={busy} disabled={!newName.trim()} onClick={createFolder}>Create</Button>
          </div>
        )}
        <div role="tree" aria-label="Destination folder" className="h-[280px] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-1">
          {q ? flat.map((f) => optionRow(f, 0, folderPath(tree, f.id), false)) : branch(null, 0)}
          {q && flat.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No folders match</div>}
        </div>
        <ErrorBanner message={err} />
      </div>
    </Dialog>
  );
}
