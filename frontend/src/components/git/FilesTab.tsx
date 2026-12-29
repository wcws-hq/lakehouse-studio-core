// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, File as FileIcon, FilePlus, Folder, NotebookText, Pencil, RotateCcw, Save, Trash2 } from "lucide-react";
import { Badge, Breadcrumb, Button, Dialog, EmptyState, IconButton, Spinner, cx, toast } from "@/components/shell";
import { ConfirmDialog, PromptDialog } from "./Dialogs";
import { CodeView } from "./Monaco";
import type { RepoCtx } from "./ctx";
import type { FileContent, Status, TreeItem } from "./types";
import { ErrorBox, GIT_WRITE_REASON, PaneSkeleton, StatusLetter, dirName, errorMessage, get, qs, send, useLoad } from "./ui";

const sortItems = (items: TreeItem[]) => [...items].sort((a, b) => (a.type === b.type ? a.name.localeCompare(b.name) : a.type === "dir" ? -1 : 1));
const size = (n: number) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);

/** Unsaved edits per file, so leaving the Files tab and coming back keeps them. `base` is the content the edit started from: a draft over a file that changed on disk since (a checkout or a pull) is dropped. */
const drafts = new Map<string, { base: string; text: string }>();
const draftKey = (repoId: string, path: string) => `${repoId}:${path}`;

function FileEditor({ ctx, file, dirtyRef, onDeleted, onMoved }: { ctx: RepoCtx; file: FileContent; dirtyRef: { current: boolean }; onDeleted: () => void; onMoved: (dest: string) => void }) {
  const router = useRouter();
  const draft = drafts.get(draftKey(ctx.id, file.path));
  const [text, setText] = useState(draft && draft.base === file.content ? draft.text : file.content);
  const [saved, setSaved] = useState(file.content);
  const [saving, setSaving] = useState(false);
  const [opening, setOpening] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [moving, setMoving] = useState(false);
  const [warnings, setWarnings] = useState<{ node: string; items: string[] } | null>(null);
  const dirty = text !== saved;
  useEffect(() => {
    dirtyRef.current = dirty;
    if (dirty) drafts.set(draftKey(ctx.id, file.path), { base: saved, text }); else drafts.delete(draftKey(ctx.id, file.path));
    return () => { dirtyRef.current = false; };
  }, [dirty, text, saved, ctx.id, file.path, dirtyRef]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const isNotebook = file.notebook === true || file.path.toLowerCase().endsWith(".ipynb");
  const textual = !file.binary && !file.too_large;

  const save = async () => {
    if (!textual || !dirty || saving || !ctx.canChange) return;
    setSaving(true);
    try {
      ctx.setStatus(await send<Status>("PUT", `/repos/${ctx.id}/file`, { path: file.path, content: text }));
      setSaved(text);
      toast.success(`Saved ${file.path}`);
    } catch (e) { toast.error(e); }
    finally { setSaving(false); }
  };

  const openNotebook = async () => {
    setOpening(true);
    try {
      const r = await send<{ node_id: string; format: string; warnings: string[] }>("POST", `/repos/${ctx.id}/notebook`, { path: file.path });
      if (r.warnings?.length) setWarnings({ node: r.node_id, items: r.warnings });
      else router.push(`/workspace/notebook/${r.node_id}`);
    } catch (e) { toast.error(e); setOpening(false); }
  };

  const parts = file.path.split("/");
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-10 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
        <Breadcrumb className="min-w-0 flex-1" items={[{ label: ctx.repo.name }, ...parts.map((p) => ({ label: p }))]} />
        {dirty && <Badge tone="warn">Unsaved</Badge>}
        {isNotebook && <Button size="sm" icon={<NotebookText />} loading={opening} disabled={dirty || !ctx.canChange} title={!ctx.canChange ? GIT_WRITE_REASON : dirty ? "Save the file before opening it as a notebook" : undefined} onClick={openNotebook}>Open as notebook</Button>}
        <Button size="sm" icon={<RotateCcw />} disabled={!dirty} onClick={() => setText(saved)}>Revert</Button>
        <Button size="sm" variant="primary" icon={<Save />} loading={saving} disabled={!dirty || !textual || !ctx.canChange} title={ctx.canChange ? undefined : GIT_WRITE_REASON} onClick={save}>Save</Button>
        <IconButton label="Rename or move file" icon={<Pencil />} size="sm" disabled={dirty || !ctx.canChange} title={!ctx.canChange ? GIT_WRITE_REASON : dirty ? "Save or revert the file before moving it" : undefined} onClick={() => setMoving(true)} />
        <IconButton label="Delete file" icon={<Trash2 />} size="sm" disabled={!ctx.canChange} title={ctx.canChange ? undefined : GIT_WRITE_REASON} onClick={() => setRemoving(true)} />
      </div>
      <div className="min-h-0 flex-1">
        {file.binary && <EmptyState compact title="Binary file" description={`${size(file.size)}. Binary files cannot be shown or edited here.`} />}
        {!file.binary && file.too_large && <EmptyState compact title="File too large to edit" description={`${size(file.size)}. Files this big are not loaded into the editor.`} />}
        {textual && <CodeView path={file.path} modelKey={`${ctx.id}/file`} value={text} onChange={setText} onSave={save} readOnly={!ctx.canChange} />}
      </div>
      {removing && (
        <ConfirmDialog title="Delete file" action="Delete" danger onClose={() => setRemoving(false)}
          onConfirm={async () => { ctx.setStatus(await send<Status>("DELETE", `/repos/${ctx.id}/file${qs({ path: file.path })}`)); drafts.delete(draftKey(ctx.id, file.path)); toast.success(`Deleted ${file.path}`); onDeleted(); }}>
          Delete {file.path} from the working tree? The deletion shows up as a change you can commit.
        </ConfirmDialog>
      )}
      {moving && (
        <PromptDialog title="Rename or move file" label="New path" initial={file.path} action="Move" hint="Relative to the repository root. Missing folders are created." onClose={() => setMoving(false)}
          onSubmit={async (dest) => {
            const clean = dest.replace(/^\/+/, "");
            if (clean === file.path) return;
            ctx.setStatus(await send<Status>("POST", `/repos/${ctx.id}/file/move`, { source: file.path, dest: clean }));
            toast.success(`Moved ${file.path} to ${clean}`);
            drafts.delete(draftKey(ctx.id, file.path));
            onMoved(clean);
          }} />
      )}
      {warnings && (
        <Dialog title="Notebook opened with warnings" onClose={() => router.push(`/workspace/notebook/${warnings.node}`)} width={520}
          footer={<Button variant="primary" onClick={() => router.push(`/workspace/notebook/${warnings.node}`)}>Open notebook</Button>}>
          <ul className="list-disc pl-5">{warnings.items.map((w, i) => <li key={i}>{w}</li>)}</ul>
        </Dialog>
      )}
    </div>
  );
}

function FileLoader({ ctx, path, dirtyRef, onDeleted, onMoved }: { ctx: RepoCtx; path: string; dirtyRef: { current: boolean }; onDeleted: () => void; onMoved: (dest: string) => void }) {
  const head = ctx.status?.head ?? "";
  const q = useLoad(`file:${ctx.id}:${path}:${head}`, () => get<FileContent>(`/repos/${ctx.id}/file${qs({ path })}`));
  if (q.error) return <div className="p-3"><ErrorBox onRetry={q.reload}>{q.error}</ErrorBox></div>;
  if (!q.data) return <PaneSkeleton label="Loading file" />;
  return <FileEditor ctx={ctx} file={q.data} dirtyRef={dirtyRef} onDeleted={onDeleted} onMoved={onMoved} />;
}

export default function FilesTab({ ctx }: { ctx: RepoCtx }) {
  const { id, status } = ctx;
  const head = status?.head ?? "";
  const [dirs, setDirs] = useState<Record<string, TreeItem[]>>({});
  const [dirErr, setDirErr] = useState<Record<string, string>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const dirtyRef = useRef(false);
  const expandedRef = useRef(expanded);
  useEffect(() => { expandedRef.current = expanded; });

  const loadDir = useCallback((p: string) => {
    get<{ items: TreeItem[] }>(`/repos/${id}/tree${qs({ path: p })}`).then(
      (r) => { setDirs((d) => ({ ...d, [p]: sortItems(r.items) })); setDirErr((d) => { const n = { ...d }; delete n[p]; return n; }); },
      (e) => setDirErr((d) => ({ ...d, [p]: errorMessage(e) })),
    );
  }, [id]);

  // Load the root, and again for every open folder whenever the checked out commit changes (pull, checkout, merge).
  useEffect(() => { for (const p of ["", ...expandedRef.current]) loadDir(p); }, [head, loadDir]);

  const changed = new Map<string, string>();
  const changedDirs = new Set<string>();
  for (const f of status?.files ?? []) {
    changed.set(f.path, f.conflict ? "U" : f.untracked ? "?" : f.staged && !f.unstaged ? f.index : f.worktree);
    for (let d = dirName(f.path); d; d = dirName(d)) changedDirs.add(d);
  }

  const toggle = (p: string) => {
    const next = new Set(expanded);
    if (next.has(p)) next.delete(p); else { next.add(p); if (!dirs[p]) loadDir(p); }
    setExpanded(next);
  };
  const choose = (p: string) => { if (p === selected) return; if (dirtyRef.current) setPending(p); else setSelected(p); };

  const row = (it: TreeItem, depth: number) => {
    const isDir = it.type === "dir";
    const open = expanded.has(it.path);
    const letter = changed.get(it.path);
    return (
      <div key={it.path}>
        <button type="button" onClick={() => (isDir ? toggle(it.path) : choose(it.path))} style={{ paddingLeft: 8 + depth * 14 }} title={it.path}
          className={cx("flex h-7 w-full cursor-pointer items-center gap-1 pr-2 text-left", selected === it.path ? "bg-[var(--selected)]" : "hover:bg-[var(--hover)]")}>
          {isDir ? (open ? <ChevronDown size={14} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={14} className="shrink-0 text-[var(--muted)]" />) : <span className="w-[14px] shrink-0" />}
          {isDir ? <Folder size={14} fill="currentColor" fillOpacity={0.35} className="shrink-0 text-[var(--accent-5)]" /> : <FileIcon size={14} className="shrink-0 text-[var(--muted)]" />}
          <span className="min-w-0 flex-1 truncate">{it.name}</span>
          {letter && !isDir && <StatusLetter code={letter} />}
          {isDir && changedDirs.has(it.path) && <span title="Contains changes" className="size-1.5 shrink-0 rounded-full bg-[var(--warn)]" />}
        </button>
        {isDir && open && (
          <>
            {dirErr[it.path] && <div className="px-3 py-1 text-[12px] text-[var(--err)]" style={{ paddingLeft: 22 + depth * 14 }}>{dirErr[it.path]}</div>}
            {!dirs[it.path] && !dirErr[it.path] && <div className="flex h-7 items-center gap-2 text-[var(--muted)]" style={{ paddingLeft: 22 + depth * 14 }}><Spinner size={12} />Loading</div>}
            {dirs[it.path]?.length === 0 && <div className="h-7 text-[12px] leading-7 text-[var(--muted)]" style={{ paddingLeft: 22 + depth * 14 }}>Empty folder</div>}
            {dirs[it.path]?.map((c) => row(c, depth + 1))}
          </>
        )}
      </div>
    );
  };

  const afterDelete = () => {
    if (selected) loadDir(dirName(selected));
    dirtyRef.current = false;
    setSelected(null);
  };

  const reveal = (path: string) => {
    const next = new Set(expanded);
    for (let d = dirName(path); d; d = dirName(d)) { next.add(d); loadDir(d); }
    setExpanded(next);
    loadDir("");
  };

  const afterMove = (dest: string) => {
    if (selected) loadDir(dirName(selected));
    reveal(dest);
    dirtyRef.current = false;
    setSelected(dest);
  };

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)] md:flex-row">
      <div className="flex max-h-[55%] w-full shrink-0 flex-col border-b border-[var(--divider)] md:max-h-none md:w-[320px] md:border-b-0 md:border-r">
        <div className="flex h-10 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
          <span className="min-w-0 flex-1 truncate font-semibold">{ctx.repo.name}</span>
          <Button size="sm" icon={<FilePlus />} disabled={!ctx.canChange} title={ctx.canChange ? undefined : GIT_WRITE_REASON} onClick={() => setCreating(true)}>New file</Button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto py-1">
          {dirErr[""] && <div className="p-3"><ErrorBox onRetry={() => loadDir("")}>{dirErr[""]}</ErrorBox></div>}
          {!dirs[""] && !dirErr[""] && <PaneSkeleton label="Loading files" lines={6} />}
          {dirs[""]?.length === 0 && <EmptyState compact title="No files" description="This repository has no files yet. Create one to get started." />}
          {dirs[""]?.map((it) => row(it, 0))}
        </div>
      </div>
      <div className="min-h-0 min-w-0 flex-1">
        {selected ? <FileLoader key={selected} ctx={ctx} path={selected} dirtyRef={dirtyRef} onDeleted={afterDelete} onMoved={afterMove} /> : <EmptyState title="Select a file" description="Pick a file in the tree to view or edit it." />}
      </div>
      {pending && (
        <ConfirmDialog title="Discard unsaved changes" action="Discard and switch" danger onClose={() => setPending(null)} onConfirm={() => { if (selected) drafts.delete(draftKey(id, selected)); dirtyRef.current = false; setSelected(pending); }}>
          The open file has changes that are not saved. Switching files discards them.
        </ConfirmDialog>
      )}
      {creating && (
        <PromptDialog title="New file" label="File path" initial={selected && dirName(selected) ? `${dirName(selected)}/` : ""} placeholder="src/job.py" action="Create"
          hint="Relative to the repository root. Missing folders are created." onClose={() => setCreating(false)}
          onSubmit={async (path) => {
            const clean = path.replace(/^\/+/, "");
            ctx.setStatus(await send<Status>("POST", `/repos/${id}/file`, { path: clean }));
            reveal(clean);
            toast.success(`Created ${clean}`);
            dirtyRef.current = false;
            setSelected(clean);
          }} />
      )}
    </div>
  );
}
