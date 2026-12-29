// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useRouter } from "next/navigation";
import { ArrowDownWideNarrow, ArrowLeft, Check, ChevronDown, ChevronsDownUp, EllipsisVertical, GitBranch, House, Plus, RotateCw, SlidersHorizontal, Star, Trash2, Users, X, type LucideIcon } from "lucide-react";
import { Button, EmptyState, IconButton, IconTile, Menu, SearchInput, Skeleton, toast, type Hue, type MenuEntry } from "@/components/shell";
import { ConfirmDialog, NameDialog } from "@/components/workspace/BrowserDialogs";
import { ImportDialog } from "@/components/workspace/NotebookIo";
import { localStamp } from "@/components/workspace/ui";
import type { FileItem, FileKind, FileRef } from "../types";
import { FILE_KIND_LABEL, fileIcon, fileUrl } from "./fileKit";
import { FileRow, rowKey } from "./FileRow";
import { GIT_ID, HOME_ID, USERS_ID, canTrash, createFolder, createNotebook, emptyTrash, getItem, listItems, type FolderListing } from "./filesApi";
import { useFilesPrefs, type FilesRoot, type FilesSort } from "./filesPrefs";
import type { FileActions } from "./useFileActions";

type Props = {
  activeFile: FileRef | null;
  /** Bump `nonce` to expand the tree to the item, scroll to it and highlight it. */
  reveal: { kind: FileKind; id: string; nonce: number } | null;
  actions: FileActions;
  /** Increment after anything changed the workspace (the action handlers fire) to refetch the lists. */
  refreshKey?: number;
  /** Called for query and alert items; notebooks, dashboards and visual data prep flows are opened by the panel itself. */
  onOpen: (item: FileItem) => void;
  onNewQuery: (parentId: string) => void;
  onNewAlert?: (parentId: string) => void;
  onClose: () => void;
  onItemContext: (item: FileItem, at: { x: number; y: number }) => void;
};

const FOLDER_ROOTS: FilesRoot[] = ["home", "shared", "git-folders"];
const ROOT_LABEL: Record<FilesRoot, string> = { home: "Home", shared: "Shared", "git-folders": "Git folders", favorites: "Favorites", trash: "Trash" };
const ROOT_ICON: Record<FilesRoot, LucideIcon> = { home: House, shared: Users, "git-folders": GitBranch, favorites: Star, trash: Trash2 };
const ROOT_HUE: Record<FilesRoot, Hue> = { home: "blue", shared: "emerald", "git-folders": "violet", favorites: "amber", trash: "rose" };
const TYPE_OPTIONS: { value: "" | FileKind; label: string }[] = [
  { value: "", label: "All" },
  { value: "query", label: "Queries" },
  { value: "alert", label: "Alerts" },
  { value: "notebook", label: "Notebooks" },
  { value: "file", label: "Files" },
  { value: "dashboard", label: "Dashboards" },
  { value: "prep", label: "Visual data prep" },
  { value: "folder", label: "Folders" },
];
const SORT_OPTIONS: { value: FilesSort; label: string }[] = [
  { value: "name", label: "Name (A to Z)" },
  { value: "name-desc", label: "Name (Z to A)" },
  { value: "modified", label: "Last modified" },
];

const stamp = (v: number | string) => (typeof v === "number" ? v : Date.parse(v) || 0);
const dirname = (path: string) => path.slice(0, path.lastIndexOf("/")) || "/";
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/** Folders first, then by the chosen order. */
function sorted(items: FileItem[], sort: FilesSort): FileItem[] {
  return [...items].sort((a, b) => {
    if ((a.kind === "folder") !== (b.kind === "folder")) return a.kind === "folder" ? -1 : 1;
    if (sort === "modified") return stamp(b.updated_at) - stamp(a.updated_at) || collator.compare(a.name, b.name);
    return sort === "name-desc" ? collator.compare(b.name, a.name) : collator.compare(a.name, b.name);
  });
}

type Row =
  | { type: "item"; item: FileItem; depth: number; expandable: boolean; open: boolean; hint: string | null }
  | { type: "note"; id: string; depth: number; text: string };

type FlatState = { scope: string; gen: string; data?: FolderListing; error?: string };
type Kids = { map: Record<string, FileItem[]>; fresh: Record<string, string>; error: string | null };

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export default function FilesPanel({ activeFile, reveal, actions, refreshKey = 0, onOpen, onNewQuery, onNewAlert, onClose, onItemContext }: Props) {
  const router = useRouter();
  const [prefs, setPrefs] = useFilesPrefs();
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [kind, setKind] = useState("");
  const [nonce, setNonce] = useState(0);
  const [flash, setFlash] = useState<string | null>(null);
  const [focusKey, setFocusKey] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ type: "folder" | "import" | "empty"; parentId: string } | null>(null);
  const [flat, setFlat] = useState<FlatState | null>(null);
  const [kids, setKids] = useState<Kids>({ map: {}, fresh: {}, error: null });
  const list = useRef<HTMLDivElement>(null);
  const inflight = useRef(new Set<string>());
  const pendingScroll = useRef<string | null>(null);
  const latest = useRef(prefs);
  useEffect(() => { latest.current = prefs; });

  const { root, tree: treeOn, expanded } = prefs;
  const view = root === "favorites" ? "favorites" : root === "trash" ? "trash" : "folder";
  const inTrash = view === "trash";
  const q = debounced.trim();
  const searching = q !== "" || kind !== "";
  const mode = view === "folder" && treeOn && !searching ? "tree" : "flat";
  const gen = `${refreshKey}:${nonce}`;
  const folderId = prefs.folder;
  const parentForList = view !== "folder" ? "" : treeOn ? root : folderId;
  const scope = `${view}|${parentForList}|${q}|${kind}`;
  const expandedSet = useMemo(() => new Set(expanded), [expanded]);

  useEffect(() => {
    const t = setTimeout(() => setDebounced(query), 250);
    return () => clearTimeout(t);
  }, [query]);

  useEffect(() => {
    if (!flash) return;
    const t = setTimeout(() => setFlash(null), 1800);
    return () => clearTimeout(t);
  }, [flash]);

  // flat listing: a folder, favorites, trash, or recursive search results
  useEffect(() => {
    if (mode === "tree") return;
    if (flat && flat.scope === scope && flat.gen === gen) return;
    let live = true;
    listItems({ view, parent: parentForList, q, kind, recursive: searching && view === "folder" })
      .then((data) => { if (live) setFlat({ scope, gen, data }); })
      .catch((e) => { if (live) setFlat({ scope, gen, error: message(e) }); });
    return () => { live = false; };
  }, [mode, scope, gen, view, parentForList, q, kind, searching, flat]);

  // tree listing: the root and every expanded folder, fetched lazily
  const wanted = useMemo(() => (mode === "tree" ? [root, ...expanded.filter((id) => id !== root)] : []), [mode, root, expanded]);
  useEffect(() => {
    for (const id of wanted) {
      const key = `${gen}|${id}`;
      if (kids.fresh[id] === gen || inflight.current.has(key)) continue;
      inflight.current.add(key);
      listItems({ view: "folder", parent: id })
        .then((l) => setKids((p) => ({ map: { ...p.map, [id]: l.items }, fresh: { ...p.fresh, [id]: gen }, error: id === root ? null : p.error })))
        .catch((e) => {
          if (id === root) setKids((p) => ({ ...p, error: message(e) }));
          else setPrefs({ expanded: latest.current.expanded.filter((x) => x !== id) });
        });
    }
  }, [wanted, gen, kids.fresh, root, setPrefs]);

  const flatData = flat && flat.scope === scope ? flat : null;
  const rows = useMemo<Row[]>(() => {
    if (mode === "tree") {
      const out: Row[] = [];
      const walk = (parent: string, depth: number) => {
        const items = kids.map[parent];
        if (!items) { if (parent !== root) out.push({ type: "note", id: `loading:${parent}`, depth, text: "Loading..." }); return; }
        if (items.length === 0 && depth > 0) out.push({ type: "note", id: `empty:${parent}`, depth, text: "Empty" });
        for (const item of sorted(items, prefs.sort)) {
          const open = item.kind === "folder" && expandedSet.has(item.id);
          out.push({ type: "item", item, depth, expandable: item.kind === "folder", open, hint: null });
          if (open) walk(item.id, depth + 1);
        }
      };
      walk(root, 0);
      return out;
    }
    return sorted(flatData?.data?.items ?? [], prefs.sort).map((item) => ({
      type: "item", item, depth: 0, expandable: false, open: false,
      hint: inTrash ? (item.origin_path ?? null) : searching ? dirname(item.path) : null,
    }));
  }, [mode, kids.map, root, prefs.sort, expandedSet, flatData, inTrash, searching]);

  const itemRows = useMemo(() => rows.filter((r): r is Extract<Row, { type: "item" }> => r.type === "item"), [rows]);
  const tabKey = itemRows.some((r) => rowKey(r.item) === focusKey) ? focusKey : itemRows[0] ? rowKey(itemRows[0].item) : null;
  const activeKey = activeFile ? rowKey(activeFile) : null;

  const loading = mode === "tree" ? !kids.map[root] && !kids.error : flatData === null;
  const error = mode === "tree" ? kids.error : flatData?.error;
  const refresh = () => setNonce((n) => n + 1);

  // scroll a revealed row into view once it is rendered
  useEffect(() => {
    const key = pendingScroll.current;
    if (!key) return;
    const el = list.current?.querySelector<HTMLElement>(`[data-file-key="${CSS.escape(key)}"]`);
    if (!el) return;
    pendingScroll.current = null;
    el.scrollIntoView({ block: "center" });
  }, [rows]);

  const revealItem = useCallback(async (target: FileRef, enter = false) => {
    try {
      const item = await getItem(target);
      const crumbs = item.breadcrumb.map((c) => c.id).filter((id) => id !== item.id);
      const trashed = item.trashed_at !== null;
      const nextRoot: FilesRoot = trashed ? "trash" : ((crumbs[0] ?? item.id) as FilesRoot);
      const root2: FilesRoot = FOLDER_ROOTS.includes(nextRoot) || nextRoot === "trash" ? nextRoot : "home";
      const parent = item.parent_id ?? HOME_ID;
      const enterFolder = enter && item.kind === "folder";
      const folder = enterFolder ? item.id : parent;
      const open = trashed ? [] : [...crumbs.filter((id) => id !== root2), ...(enterFolder ? [item.id] : [])];
      setQuery("");
      setDebounced("");
      setKind("");
      setPrefs({ root: root2, folder: trashed ? root2 : folder, expanded: [...new Set([...latest.current.expanded, ...open])] });
      pendingScroll.current = rowKey(item);
      setFlash(rowKey(item));
    } catch (e) { toast.error(e); }
  }, [setPrefs]);

  const revealed = useRef<number | null>(null);
  useEffect(() => {
    if (!reveal || revealed.current === reveal.nonce) return;
    revealed.current = reveal.nonce;
    void revealItem({ kind: reveal.kind, id: reveal.id });
  }, [reveal, revealItem]);

  const switchRoot = (r: FilesRoot) => {
    setQuery("");
    setDebounced("");
    setKind("");
    setPrefs({ root: r, folder: r });
  };

  const toggle = (id: string) => setPrefs({ expanded: expandedSet.has(id) ? expanded.filter((x) => x !== id) : [...expanded, id] });

  const openItem = (item: FileItem) => {
    if (item.kind === "query" || item.kind === "alert") onOpen(item);
    else if (item.kind !== "folder") router.push(fileUrl(item));
  };

  const enter = (item: FileItem) => {
    if (inTrash) return;
    if (item.kind !== "folder") { openItem(item); return; }
    if (mode === "tree") { toggle(item.id); setPrefs({ folder: item.id }); return; }
    if (searching) { void revealItem(item, true); return; }
    setPrefs({ folder: item.id });
  };

  const click = (item: FileItem) => {
    setFocusKey(rowKey(item));
    if (inTrash) return;
    if (mode === "tree") setPrefs({ folder: item.kind === "folder" ? item.id : (item.parent_id ?? root) });
    if (item.kind === "folder") { if (mode === "tree") toggle(item.id); return; }
    openItem(item);
  };

  const keys = (e: KeyboardEvent<HTMLDivElement>) => {
    const el = (e.target as HTMLElement).closest<HTMLElement>("[data-file-key]");
    if (!el || !list.current) return;
    const row = itemRows.find((r) => rowKey(r.item) === el.dataset.fileKey);
    if (!row) return;
    const els = [...list.current.querySelectorAll<HTMLElement>("[data-file-key]")];
    const i = els.indexOf(el);
    const item = row.item;
    const stop = () => { e.preventDefault(); e.stopPropagation(); };
    if (e.key === "ArrowDown") { stop(); els[Math.min(els.length - 1, i + 1)]?.focus(); }
    else if (e.key === "ArrowUp") { stop(); els[Math.max(0, i - 1)]?.focus(); }
    else if (e.key === "Home") { stop(); els[0]?.focus(); }
    else if (e.key === "End") { stop(); els[els.length - 1]?.focus(); }
    else if (e.key === "ArrowRight" && mode === "tree" && row.expandable) {
      stop();
      if (!row.open) toggle(item.id); else els[i + 1]?.focus();
    } else if (e.key === "ArrowLeft" && mode === "tree") {
      stop();
      if (row.expandable && row.open) { toggle(item.id); return; }
      const level = Number(el.getAttribute("aria-level"));
      for (let j = i - 1; j >= 0; j--) if (Number(els[j].getAttribute("aria-level")) < level) { els[j].focus(); break; }
    } else if (e.key === "Enter") { stop(); enter(item); }
    else if (e.key === "F2" && !inTrash) { stop(); actions.rename(item); }
    else if (e.key === "Delete" && !inTrash && canTrash(item.kind)) { stop(); actions.trash(item); }
    else if (e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey)) {
      stop();
      const r = el.getBoundingClientRect();
      onItemContext(item, { x: r.left + 24, y: r.bottom });
    }
  };

  // ----- header pieces
  const rootEntries: MenuEntry[] = (["home", "shared", "git-folders", "favorites", "trash"] as FilesRoot[]).flatMap((r) => {
    const Icon = ROOT_ICON[r];
    const entry: MenuEntry = { label: ROOT_LABEL[r], icon: <Icon />, trailing: root === r ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => switchRoot(r) };
    return r === "favorites" ? [{ type: "separator" } as MenuEntry, entry] : [entry];
  });
  const RootIcon = ROOT_ICON[root];

  const crumbs = flatData?.data?.folder?.breadcrumb ?? [];
  const parentCrumb = crumbs.length > 1 ? crumbs[crumbs.length - 2] : null;
  const folderMode = view === "folder" && !treeOn;
  const createParent = folderId;
  const canCreate = view === "folder" && createParent !== GIT_ID && createParent !== USERS_ID;

  const moreEntries: MenuEntry[] = inTrash
    ? [{ label: "Empty trash", icon: <Trash2 />, danger: true, onSelect: () => setDialog({ type: "empty", parentId: "" }) }]
    : [
      { label: "New query", icon: fileIcon("query"), disabled: !canCreate, onSelect: () => onNewQuery(createParent) },
      ...(onNewAlert ? [{ label: "New alert", icon: fileIcon("alert"), disabled: !canCreate, onSelect: () => onNewAlert(createParent) } as MenuEntry] : []),
      {
        label: "New notebook", icon: fileIcon("notebook"), disabled: !canCreate,
        onSelect: () => createNotebook(createParent, `New Notebook ${localStamp()}`).then((n) => { toast.success("Notebook created"); refresh(); router.push(fileUrl(n)); }).catch((e) => toast.error(e)),
      },
      { label: "New folder", icon: fileIcon("folder"), disabled: !canCreate, onSelect: () => setDialog({ type: "folder", parentId: createParent }) },
      { type: "separator" },
      { label: "Import notebook...", disabled: !canCreate, onSelect: () => setDialog({ type: "import", parentId: createParent }) },
    ];

  const empty = searching ? { art: "search" as const, title: "No items match your search", description: "Try another name or clear the type filter." }
    : view === "favorites" ? { art: "list" as const, title: "No favorites yet", description: "Items you add to favorites appear here." }
    : inTrash ? { art: "folder" as const, title: "Trash is empty", description: "Deleted queries and folders wait here until you restore or delete them for good." }
    : { art: "folder" as const, title: "This folder is empty", description: "Create a query or a folder with New query or the menu." };

  return (
    <div className="flex h-full min-h-0 w-[270px] shrink-0 flex-col bg-[var(--bg)]">
      <div className="flex h-12 shrink-0 items-center gap-1 border-b border-[var(--divider)] pr-2">
        <Menu items={rootEntries} triggerClassName="min-w-0 flex-1" width={250} trigger={
          <button type="button" aria-label={`Files root: ${ROOT_LABEL[root]}`} className="flex h-12 w-full items-center gap-2.5 px-3 text-[13px] font-semibold hover:bg-[var(--hover)]">
            <IconTile icon={<RootIcon />} hue={ROOT_HUE[root]} size="sm" />
            <span className="flex-1 truncate text-left">{ROOT_LABEL[root]}</span>
            <ChevronDown size={16} className="text-[var(--muted)]" />
          </button>
        } />
        {canCreate && <Button size="sm" variant="primary" icon={<Plus />} onClick={() => onNewQuery(createParent)}>New query</Button>}
      </div>
      <div className="flex h-10 shrink-0 items-center gap-1 px-2">
        {view === "folder" ? (
          <Menu triggerClassName="min-w-0" items={[
            { label: "On", trailing: treeOn ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => setPrefs({ tree: true }) },
            { label: "Off", trailing: !treeOn ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => setPrefs({ tree: false }) },
          ]} trigger={
            <button type="button" aria-label={`Tree view: ${treeOn ? "ON" : "OFF"}`} className="flex h-6 items-center gap-1 whitespace-nowrap rounded px-1.5 text-[12px] text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]">
              <span>Tree view: {treeOn ? "ON" : "OFF"}</span><ChevronDown size={14} />
            </button>
          } />
        ) : <span className="px-1.5 text-[12px] text-[var(--muted)]">{ROOT_LABEL[root]}</span>}
        <span className="flex-1" />
        <IconButton label="Collapse all" icon={<ChevronsDownUp />} size="sm" disabled={mode !== "tree" || expanded.length === 0} onClick={() => setPrefs({ expanded: [] })} />
        <IconButton label="Refresh" icon={<RotateCw />} size="sm" onClick={refresh} />
        <Menu align="end" items={SORT_OPTIONS.map((o): MenuEntry => ({ label: o.label, trailing: prefs.sort === o.value ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => setPrefs({ sort: o.value }) }))}
          trigger={<IconButton label="Sort" icon={<ArrowDownWideNarrow />} size="sm" />} />
        <Menu align="end" items={moreEntries} disabled={view === "favorites"} trigger={<IconButton label="More" icon={<EllipsisVertical />} size="sm" disabled={view === "favorites"} />} />
        <IconButton label="Close panel" icon={<X />} size="sm" onClick={onClose} />
      </div>

      {folderMode && (
        <div className="flex h-8 shrink-0 items-center gap-0.5 px-2">
          <IconButton label="Back to parent folder" icon={<ArrowLeft />} size="sm" disabled={!parentCrumb} onClick={() => parentCrumb && setPrefs({ folder: parentCrumb.id })} />
          <Menu triggerClassName="min-w-0" items={crumbs.map((c, i): MenuEntry => ({
            label: c.name, icon: fileIcon("folder"), trailing: i === crumbs.length - 1 ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => setPrefs({ folder: c.id }),
          }))} trigger={
            <button type="button" aria-label="Folder path" className="flex h-6 min-w-0 items-center gap-1 rounded px-1 hover:bg-[var(--hover)]">
              {crumbs.length > 1 && <span className="text-[var(--muted)]">.../</span>}
              {fileIcon("folder")}
              <span className="truncate font-medium">{crumbs[crumbs.length - 1]?.name ?? ROOT_LABEL[root]}</span>
              <ChevronDown size={14} className="shrink-0 text-[var(--muted)]" />
            </button>
          } />
        </div>
      )}

      <div className="flex shrink-0 items-center gap-1 px-2 pb-2 pt-1">
        <SearchInput value={query} onValueChange={setQuery} placeholder="Type to search" aria-label="Search files" wrapperClassName="min-w-0 flex-1" />
        <Menu align="end" items={TYPE_OPTIONS.map((o): MenuEntry => ({
          label: o.label, trailing: kind === o.value ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => setKind(o.value),
        }))} trigger={<IconButton label={kind ? `Filter: ${FILE_KIND_LABEL[kind as FileKind]}` : "Filter by type"} icon={<SlidersHorizontal />} active={kind !== ""} />} />
      </div>

      <div ref={list} role="tree" aria-label="Workspace files" className="min-h-0 flex-1 overflow-auto pb-3" onKeyDown={keys} onFocus={(e) => {
        const key = (e.target as HTMLElement).closest<HTMLElement>("[data-file-key]")?.dataset.fileKey;
        if (key) setFocusKey(key);
      }}>
        {error && (
          <div role="alert" className="mx-2 mb-2 flex flex-col gap-2 rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[13px]">
            <span className="break-words">{error}</span>
            <span className="flex gap-2">
              <Button size="sm" onClick={refresh}>Retry</Button>
              {view === "folder" && folderId !== root && <Button size="sm" onClick={() => switchRoot(root)}>Go to {ROOT_LABEL[root]}</Button>}
            </span>
          </div>
        )}
        {loading && !error && (
          <div role="status" aria-label="Loading files" className="flex flex-col gap-2 px-3 py-2">
            {[68, 52, 76, 44, 60].map((w, i) => <div key={i} className="flex items-center gap-2"><Skeleton className="size-4" /><Skeleton className="h-3" style={{ width: `${w}%` }} /></div>)}
          </div>
        )}
        {!loading && itemRows.length === 0 && !error && <EmptyState compact art={empty.art} title={empty.title} description={empty.description} />}
        {rows.map((r) => r.type === "note"
          ? <div key={r.id} className="flex h-7 items-center text-[var(--muted)]" style={{ paddingLeft: 8 + r.depth * 16 + 24 }}>{r.text}</div>
          : (
            <FileRow key={rowKey(r.item)} item={r.item} depth={r.depth} chevron={mode === "tree"} expandable={r.expandable} open={r.open}
              active={activeKey === rowKey(r.item)} current={mode === "tree" && r.item.kind === "folder" && folderId === r.item.id}
              flash={flash === rowKey(r.item)} tabbable={tabKey === rowKey(r.item)} inTrash={inTrash} hint={r.hint}
              onToggle={() => toggle(r.item.id)} onClick={() => click(r.item)} onDoubleClick={() => { if (mode === "flat" && r.item.kind === "folder") enter(r.item); }}
              onContext={(at) => onItemContext(r.item, at)}
              onRestore={() => { void actions.restore(r.item).then(refresh); }} />
          ))}
      </div>

      {dialog?.type === "folder" && (
        <NameDialog title="New folder" action="Create" onClose={() => setDialog(null)} onSubmit={async (name) => {
          const f = await createFolder(dialog.parentId, name);
          toast.success(`Folder "${f.name}" created`);
          setDialog(null);
          setPrefs({ expanded: [...new Set([...expanded, dialog.parentId])] });
          pendingScroll.current = rowKey(f);
          setFlash(rowKey(f));
          refresh();
        }} />
      )}
      {dialog?.type === "import" && <ImportDialog parentId={dialog.parentId} onClose={() => setDialog(null)} onImported={() => { setDialog(null); refresh(); }} />}
      {dialog?.type === "empty" && (
        <ConfirmDialog title="Empty trash" action="Empty trash" danger onClose={() => setDialog(null)}
          onConfirm={() => emptyTrash().then(() => { toast.success("Trash emptied"); refresh(); }).catch((e) => toast.error(e))}>
          Everything in Trash is deleted permanently. This cannot be undone.
        </ConfirmDialog>
      )}
    </div>
  );
}
