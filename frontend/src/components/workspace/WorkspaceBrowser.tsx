// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Bell, ChevronDown, Copy, CopyPlus, Download, EllipsisVertical, ExternalLink, File as FileIcon, FileCode, Folder, GitBranch, Info, LayoutDashboard, Library, NotebookText, PanelLeftClose, PanelLeftOpen, Plus, ShieldCheck, Star, TextCursorInput, Trash2, Undo2, Upload, Users } from "lucide-react";
import { api, apiAllItems } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { useRepoFolders } from "@/components/git/useRepoFolders";
import { Breadcrumb, Button, IconButton, IconTile, Menu, SearchInput, Skeleton, copyText, toast, type MenuEntry } from "@/components/shell";
import { useBelow } from "@/components/shell/navState";
import { useCapabilities } from "@/components/shell/useCapabilities";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { ImportDialog } from "./NotebookIo";
import { ErrorBanner, errorMessage, localStamp } from "./ui";
import { ItemUnavailable, failureStatus, useWorkspacePrivate } from "./privacy";
import { useHomeFolder } from "./useHomeFolder";
import { useIsAdmin } from "@/components/admin/ui";
import type { TreeFolder } from "./types";
import { BrowserDetails } from "./BrowserDetails";
import { ConfirmDialog, MoveDialog, NameDialog } from "./BrowserDialogs";
import { FilterBar, MODIFIED_MS, NO_FILTERS, type Filters } from "./BrowserFilters";
import { BrowserTable } from "./BrowserTable";
import { BrowserTree } from "./BrowserTree";
import { createFile, downloadFile, useFileLimits } from "./files/api";
import { UploadPanel } from "./files/UploadPanel";
import { useUploads } from "./files/useUploads";
import {
  EXPORT_FORMATS, GIT_ID, KindTile, SHARED_ID, USERS_ID, canTrash, HOME_ID, ROOT_ID, ancestorIds, canMoveInto, cloneNode, downloadNode, hrefOf, jsonInit, patchNode, restoreNode, trashNode,
  type BrowserNode, type BrowserView, type Listing,
} from "./BrowserShared";

type Dialog =
  | { type: "folder"; parentId: string }
  | { type: "file"; parentId: string }
  | { type: "rename"; node: BrowserNode }
  | { type: "move"; nodes: BrowserNode[] }
  | { type: "purge"; node: BrowserNode }
  | { type: "delete-link"; node: BrowserNode }
  | { type: "access"; node: BrowserNode }
  | { type: "empty" }
  | { type: "import"; parentId: string };

type Loaded = { key: string; data: Listing };

const LAYOUT_KEY = "ls-ws-tree";
const SEP: MenuEntry = { type: "separator" };
const PICKER_ID = "ws-upload-picker";
/** Node kinds that have an access list of their own. */
const ACCESS_KINDS: string[] = ["folder", "notebook", "file", "query", "dashboard", "alert"];

export default function WorkspaceBrowser() {
  const router = useRouter();
  const params = useSearchParams();
  const view: BrowserView = params.get("view") === "favorites" ? "favorites" : params.get("view") === "trash" ? "trash" : params.get("view") === "all" ? "all" : "folder";
  const folderId = params.get("f") ?? HOME_ID;
  const key = `${view}:${folderId}`;
  const privateMode = useWorkspacePrivate();
  const isAdmin = useIsAdmin();
  const home = useHomeFolder();

  const [tree, setTree] = useState<TreeFolder[]>([]);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set([USERS_ID]));
  const [expandedFor, setExpandedFor] = useState("");
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState<number | null>(null);
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [debouncedQ, setDebouncedQ] = useState("");
  const [sort, setSort] = useState(view === "trash" ? "trashed_at" : "name");
  const [order, setOrder] = useState<"asc" | "desc">(view === "trash" ? "desc" : "asc");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [detailsId, setDetailsId] = useState<string | null>(null);
  const [dragging, setDragging] = useState<BrowserNode[]>([]);
  const [treeWidth, setTreeWidth] = useState(280);
  const [treeOpen, setTreeOpen] = useState(true);
  const narrow = useBelow("md"); // the folder tree is left out of narrow windows: the breadcrumb and the list reach every folder
  const seq = useRef(0);
  const repoByFolder = useRepoFolders(tree);
  const hrefFor = (n: BrowserNode) => (n.kind === "folder" && repoByFolder.has(n.id) ? `/workspace/repos?repo=${repoByFolder.get(n.id)}` : hrefOf(n));

  const [prevKey, setPrevKey] = useState(key);
  if (key !== prevKey) {
    setPrevKey(key);
    setFilters(NO_FILTERS);
    setDebouncedQ("");
    setSelected(new Set());
    setDetailsId(null);
    setError(null);
    setFailed(null);
    setSort(view === "trash" ? "trashed_at" : "name");
    setOrder(view === "trash" ? "desc" : "asc");
  }

  const current = loaded?.key === key ? loaded.data : null;
  if (tree.length > 0 && current && expandedFor !== key) {
    setExpandedFor(key);
    if (view === "folder") setExpanded((s) => new Set([...s, ...ancestorIds(tree, current.folder?.id ?? folderId)]));
  }

  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) ?? "null") as { w?: number; open?: boolean } | null;
      /* eslint-disable react-hooks/set-state-in-effect */
      if (saved?.w) setTreeWidth(Math.max(200, Math.min(640, saved.w)));
      else if (window.innerWidth < 1200) setTreeWidth(232);
      if (saved?.open === false) setTreeOpen(false);
      /* eslint-enable react-hooks/set-state-in-effect */
    } catch { /* unreadable layout preference: keep the defaults */ }
  }, []);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedQ(filters.q), 250);
    return () => clearTimeout(t);
  }, [filters.q]);

  const owners = filters.owners.join(",");
  const modified = filters.modified;
  const recursive = filters.recursive;
  const kind = filters.kind;
  const load = useCallback(async () => {
    const mine = ++seq.current;
    const qs = new URLSearchParams({ view, q: debouncedQ, kind, owner: owners, sort, order });
    if (view === "folder") {
      qs.set("parent", folderId);
      if (recursive) qs.set("recursive", "true");
    }
    try {
      const [l, t] = await Promise.all([
        apiAllItems<Listing>(`/api/workspace/nodes?${qs}`, "items"),
        apiAllItems<{ folders: TreeFolder[] }>("/api/workspace/tree", "folders"),
      ]);
      if (mine !== seq.current) return;
      const cutoff = modified ? Date.now() - MODIFIED_MS[modified] : 0;
      setLoaded({ key, data: cutoff ? { ...l, items: l.items.filter((n) => n.updated_at >= cutoff) } : l });
      setTree(t.folders);
      setError(null);
      setFailed(null);
    } catch (e) {
      if (mine === seq.current) { setError(errorMessage(e)); setFailed(failureStatus(e)); }
    }
  }, [view, folderId, key, debouncedQ, kind, owners, modified, recursive, sort, order]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load();
  }, [load]);

  const items = useMemo(() => current?.items ?? [], [current]);
  const folder = current?.folder ?? null;
  const openId = folder?.id ?? folderId; // `home` is an alias: the open folder's real id is what the tree and the dialogs compare
  const loading = current === null && error === null;
  const unavailable = view === "folder" && (failed === 403 || failed === 404) ? failed : null;
  const inRoot = view === "folder" && folderId === ROOT_ID;
  const canChange = useCanChange(); // a read-only role is refused every change by the server, so the actions that change something are not offered
  const canCreate = canChange && view === "folder" && !inRoot && folder !== null && folder.id !== USERS_ID;
  const filtered = filters.q !== "" || filters.kind !== "" || filters.owners.length > 0 || filters.modified !== "";

  const run = useCallback(async (fn: () => Promise<unknown>, done?: string) => {
    try { await fn(); if (done) toast.success(done); await load(); } catch (e) { toast.error(e); await load(); }
  }, [load]);

  const limits = useFileLimits();
  const uploads = useUploads(limits, load);
  const [pickParent, setPickParent] = useState(""); // the folder the next chosen files go to (the picker's change event runs after this has rendered)
  const dragDepth = useRef(0);
  const [over, setOver] = useState(false);
  const uploadReason = !canChange ? READ_ONLY_REASON : view !== "folder" ? "Open a folder to upload files into it." : inRoot || folder?.id === USERS_ID || folder?.id === GIT_ID ? "Files go into a folder of your own, Shared or a Git folder's repository folder." : null;
  const canUpload = uploadReason === null && folder !== null;

  const pickFiles = (parent: string) => { setPickParent(parent); document.getElementById(PICKER_ID)?.click(); };
  const isFileDrag = (e: React.DragEvent) => dragging.length === 0 && Array.from(e.dataTransfer.types).includes("Files");
  const dropFiles = (e: React.DragEvent) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    dragDepth.current = 0;
    setOver(false);
    if (!canUpload || !folder) { toast.error(uploadReason ?? "Open a folder to upload files into it."); return; }
    const files: File[] = [];
    const refused: { name: string; message: string }[] = [];
    for (const item of Array.from(e.dataTransfer.items)) {
      if (item.kind !== "file") continue;
      if (item.webkitGetAsEntry()?.isDirectory) { refused.push({ name: item.getAsFile()?.name ?? "Folder", message: "Folders are not uploaded. Drop the files inside it." }); continue; }
      const f = item.getAsFile();
      if (f) files.push(f);
    }
    if (files.length + refused.length > 0) void uploads.start(folder.id, files, refused);
  };
  const dragHandlers = {
    onDragEnter: (e: React.DragEvent) => { if (isFileDrag(e)) { e.preventDefault(); dragDepth.current++; setOver(true); } },
    onDragOver: (e: React.DragEvent) => { if (isFileDrag(e)) { e.preventDefault(); e.dataTransfer.dropEffect = canUpload ? "copy" : "none"; } },
    onDragLeave: (e: React.DragEvent) => { if (isFileDrag(e) && --dragDepth.current <= 0) { dragDepth.current = 0; setOver(false); } },
    onDrop: dropFiles,
  };

  const sortBy = (col: string) => {
    if (sort === col) setOrder(order === "asc" ? "desc" : "asc");
    else { setSort(col); setOrder(col === "name" ? "asc" : "desc"); }
  };

  const toggleTree = (id: string) => setExpanded((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  const saveLayout = (w: number, open: boolean) => localStorage.setItem(LAYOUT_KEY, JSON.stringify({ w, open }));
  const resizeTree = (e: ReactPointerEvent<HTMLElement>) => {
    e.preventDefault();
    const origin = e.clientX;
    const start = treeWidth;
    let width = start;
    const move = (ev: PointerEvent) => { width = Math.max(200, Math.min(640, start + ev.clientX - origin)); setTreeWidth(width); };
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); saveLayout(width, true); };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  // ----- actions

  const createItem = async (what: "notebook" | "query" | "dashboard" | "alert", parentId: string) => {
    try {
      if (what === "alert") {
        router.push(`/alerts/edit?folder=${encodeURIComponent(parentId)}`);
        return;
      }
      if (what === "dashboard") {
        const d = await api<{ id: string }>("/api/dashboards", jsonInit("POST", { name: `New dashboard ${localStamp()}` }));
        if (parentId !== home?.id) await api(`/api/workspace/items/dashboard/${d.id}`, jsonInit("PATCH", { parent_id: parentId }));
        router.push(`/dashboards/${d.id}`);
        toast.success("Dashboard created");
        return;
      }
      const n = await api<BrowserNode>("/api/workspace/nodes", jsonInit("POST", { parent_id: parentId, name: `${what === "notebook" ? "New Notebook" : "New Query"} ${localStamp()}`, kind: what }));
      router.push(hrefOf(n));
      toast.success(`${what === "notebook" ? "Notebook" : "Query"} created`);
    } catch (e) { toast.error(e); }
  };

  const createEntries = (parentId: string): MenuEntry[] => parentId === GIT_ID
    ? [{ label: "Git folder", icon: <GitBranch />, onSelect: () => router.push("/workspace/repos?new=1") }]
    : [
      { label: "Folder", icon: <Folder />, onSelect: () => setDialog({ type: "folder", parentId }) },
      { label: "File", icon: <FileIcon />, onSelect: () => setDialog({ type: "file", parentId }) },
      { label: "Upload files", icon: <Upload />, onSelect: () => pickFiles(parentId) },
      SEP,
      { label: "Notebook", icon: <NotebookText />, onSelect: () => createItem("notebook", parentId) },
      { label: "Query", icon: <FileCode />, onSelect: () => createItem("query", parentId) },
      { label: "Alert", icon: <Bell />, onSelect: () => createItem("alert", parentId) },
      { label: "Dashboard", icon: <LayoutDashboard />, onSelect: () => createItem("dashboard", parentId) },
      { label: "Git folder", icon: <GitBranch />, onSelect: () => router.push("/workspace/repos?new=1") },
    ];

  const trashNodes = (nodes: BrowserNode[]) => {
    const movable = nodes.filter((n) => !n.is_root && canTrash(n.kind));
    if (movable.length === 0) return;
    setSelected(new Set());
    run(async () => {
      for (const n of movable) await trashNode(n);
      toast.success(movable.length === 1 ? `Moved "${movable[0].name}" to trash` : `Moved ${movable.length} items to trash`, {
        action: { label: "Undo", onClick: () => { void run(async () => { for (const n of movable) await restoreNode(n); }, movable.length === 1 ? `Restored "${movable[0].name}"` : `Restored ${movable.length} items`); } },
      });
    });
  };

  const moveNodes = async (nodes: BrowserNode[], parentId: string, quiet = false) => {
    for (const n of nodes) await patchNode(n, { parent_id: parentId }, quiet);
    setSelected(new Set());
    toast.success(nodes.length === 1 ? `Moved "${nodes[0].name}"` : `Moved ${nodes.length} items`);
  };

  const toggleStar = (n: BrowserNode) => run(() => patchNode(n, { starred: !n.starred }), n.starred ? "Removed from favorites" : "Added to favorites");

  const { notebookExport } = useCapabilities();
  const downloadEntries = (n: BrowserNode): MenuEntry[] =>
    EXPORT_FORMATS.map((f) => ({ label: f.label, onSelect: () => run(() => downloadNode(n, f.format)) }));

  const copyEntry = (n: BrowserNode): MenuEntry => ({
    label: "Copy URL/path", icon: <Copy />, items: [
      { label: "URL", onSelect: () => copyText(`${window.location.origin}${hrefOf(n)}`, "URL") },
      { label: "Full path", onSelect: () => copyText(n.path, "Path") },
    ],
  });

  const starEntry = (n: BrowserNode): MenuEntry => ({
    label: n.starred ? "Remove from favorites" : "Add to favorites", icon: <Star />, onSelect: () => toggleStar(n),
  });

  const entriesFor = (n: BrowserNode, panel = false): MenuEntry[] => {
    if (view === "trash") {
      if (!canChange || n.can_manage === false) return [];
      return [
        { label: "Restore", icon: <Undo2 />, onSelect: () => run(() => restoreNode(n), `Restored "${n.name}"`) },
        { label: "Delete permanently", icon: <Trash2 />, danger: true, onSelect: () => setDialog({ type: "purge", node: n }) },
      ];
    }
    const isFolder = n.kind === "folder";
    const deletable = n.kind === "prep";
    const out: MenuEntry[] = [];
    if (!panel) out.push({ label: "Open in new browser tab", icon: <ExternalLink />, onSelect: () => window.open(hrefOf(n), "_blank", "noopener") }, { label: "View details", icon: <Info />, onSelect: () => setDetailsId(n.id) });
    out.push(copyEntry(n));
    if (ACCESS_KINDS.includes(n.kind) && n.id !== ROOT_ID) out.push({ label: "Manage access", icon: <ShieldCheck />, onSelect: () => setDialog({ type: "access", node: n }) });
    if (canChange && isFolder && n.id !== ROOT_ID && n.id !== USERS_ID) out.push(SEP, { label: "Create", icon: <Plus />, items: createEntries(n.id) });
    if (canChange && n.id !== ROOT_ID) {
      out.push(SEP, { label: "Rename", icon: <TextCursorInput />, disabled: n.is_root, onSelect: () => setDialog({ type: "rename", node: n }) });
      out.push({ label: "Move", icon: <Folder />, disabled: n.is_root, onSelect: () => setDialog({ type: "move", nodes: [n] }) });
      if (ACCESS_KINDS.includes(n.kind) && canMoveInto(tree, [n], SHARED_ID)) out.push({ label: "Move to Shared", icon: <Users />, onSelect: () => run(() => moveNodes([n], SHARED_ID)) });
      out.push({ label: "Clone", icon: <CopyPlus />, disabled: n.is_root, onSelect: () => run(() => cloneNode(n), `Cloned "${n.name}"`) });
    }
    if (canChange && isFolder && n.id !== ROOT_ID && n.id !== USERS_ID) out.push(SEP, { label: "Import", icon: <Upload />, onSelect: () => setDialog({ type: "import", parentId: n.id }) });
    if (notebookExport && isFolder && n.id !== ROOT_ID) out.push({ label: "Download as", icon: <Download />, items: downloadEntries(n) });
    if (notebookExport && n.kind === "notebook") out.push(SEP, { label: "Download as", icon: <Download />, items: downloadEntries(n) });
    if (n.kind === "file") out.push(SEP, { label: "Download", icon: <Download />, onSelect: () => run(() => downloadFile(n)) });
    if (canChange && n.id !== ROOT_ID) out.push(SEP, starEntry(n));
    if (!canChange) return out;
    if (deletable) out.push(SEP, { label: "Delete", icon: <Trash2 />, danger: true, onSelect: () => setDialog({ type: "delete-link", node: n }) });
    else if (n.id !== ROOT_ID && canTrash(n.kind)) out.push(SEP, { label: isFolder ? "Move this folder to Trash" : "Move to Trash", icon: <Trash2 />, danger: true, disabled: n.is_root, onSelect: () => trashNodes([n]) });
    return out;
  };

  const headerMenu = (f: BrowserNode): MenuEntry[] => [
    { label: "View details", icon: <Info />, onSelect: () => setDetailsId(f.id) },
    copyEntry(f),
    ...(f.id !== ROOT_ID ? [{ label: "Manage access", icon: <ShieldCheck />, onSelect: () => setDialog({ type: "access", node: f }) }] : []),
    ...(canChange ? [SEP, { label: "Import", icon: <Upload />, onSelect: () => setDialog({ type: "import", parentId: f.id }) }] : notebookExport ? [SEP] : []),
    ...(notebookExport ? [{ label: "Download as", icon: <Download />, items: downloadEntries(f) }] : []),
    ...(canChange ? [SEP, starEntry(f)] : []),
  ];

  const detailsNode = detailsId ? items.find((n) => n.id === detailsId) ?? (folder && folder.id === detailsId ? folder : null) : null;

  const dnd = {
    canDrop: (targetId: string) => dragging.length > 0 && canMoveInto(tree, dragging, targetId),
    onDrop: (targetId: string) => {
      const nodes = dragging;
      setDragging([]);
      run(() => moveNodes(nodes, targetId));
    },
  };

  // ----- header

  const crumbs = view === "folder" && folder && folderId !== ROOT_ID
    ? [...[{ id: ROOT_ID, name: "Workspace" }, ...folder.breadcrumb.slice(0, -1)].map((c) => ({ label: c.name, href: `/workspace?f=${c.id}` })), { label: folder.name }]
    : [];
  const title = view === "favorites" ? "Favorites" : view === "trash" ? "Trash" : view === "all" ? "All workspace items" : folder?.name ?? (unavailable ? "Folder" : "");
  const headerIcon = view === "favorites" ? <IconTile icon={<Star />} hue="amber" size="lg" glow />
    : view === "trash" ? <IconTile icon={<Trash2 />} hue="rose" size="lg" glow />
    : view === "all" ? <IconTile icon={<Library />} hue="blue" size="lg" glow />
    : folder || unavailable ? <KindTile kind="folder" size="lg" glow /> : <Skeleton className="size-10 rounded-[10px]" />;
  const subtitle = view === "favorites" ? "Folders, notebooks, queries and dashboards you starred."
    : view === "trash" ? "Items stay here for 30 days. Restore them, or delete them for good sooner."
    : view === "all" ? "Every folder, notebook, query and dashboard in the workspace, whoever owns it. Only workspace admins see this view."
    : folder && home && folder.id === home.id ? (privateMode ? "Your home folder. Only you and workspace admins see what is here, unless you share it." : "Your home folder, the place where new items start.")
    : folder && folder.id === SHARED_ID ? "Everyone in the workspace can read, change and share what is in Shared."
    : folder && folder.id === USERS_ID ? (isAdmin ? "One home folder for every person in the workspace." : "Your home folder is the only one listed here.")
    : folder && folder.id !== ROOT_ID ? folder.path : folder ? "The home folders, shared folders and Git folders of this workspace." : unavailable ? "" : null;

  return (
    <div className="relative flex h-full min-h-0">
      {treeOpen && !narrow && (
        <aside className="relative flex shrink-0 flex-col border-r border-[var(--line)]" style={{ width: treeWidth }}>
          <BrowserTree tree={tree} loading={tree.length === 0 && error === null} expanded={expanded} toggle={toggleTree} folderId={openId} homeId={home?.id ?? null} view={view} dnd={dnd} isAdmin={isAdmin === true}
            hrefFor={(id) => (repoByFolder.has(id) ? `/workspace/repos?repo=${repoByFolder.get(id)}` : `/workspace?f=${id}`)} />
          <div role="separator" aria-orientation="vertical" aria-label="Resize folder tree" onPointerDown={resizeTree}
            className="absolute -right-0.5 top-0 z-10 h-full w-1 cursor-col-resize touch-none transition-colors hover:bg-[var(--accent)]" />
        </aside>
      )}
      <button type="button" aria-label={treeOpen ? "Collapse folder tree" : "Expand folder tree"} hidden={narrow}
        onClick={() => { setTreeOpen(!treeOpen); saveLayout(treeWidth, !treeOpen); }}
        className="absolute top-1/2 z-20 flex size-6 -translate-y-1/2 cursor-pointer items-center justify-center rounded-full border border-[var(--line-strong)] bg-[var(--surface-3)] text-[var(--muted)] shadow-[var(--shadow-card)] transition-colors hover:text-[var(--text)]"
        style={{ left: treeOpen ? treeWidth - 12 : 4 }}>
        {treeOpen ? <PanelLeftClose size={14} /> : <PanelLeftOpen size={14} />}
      </button>

      <div className="flex min-w-0 flex-1">
        <section className="relative flex min-h-0 min-w-0 flex-1 flex-col px-6 pb-4 pt-5 max-md:px-4" aria-label={title} {...dragHandlers}>
          {over && (
            <div role="status" className="pointer-events-none absolute inset-2 z-30 flex items-center justify-center rounded-xl border-2 border-dashed border-[var(--accent)] bg-[var(--accent-bg)] px-4 text-center text-[15px] font-semibold text-[var(--accent-text)]">
              {canUpload && folder ? `Drop files to upload them to ${folder.name}` : uploadReason}
            </div>
          )}
          <header className="shrink-0">
            {crumbs.length > 0 && <Breadcrumb items={crumbs} className="mb-2" />}
            <div className="flex flex-wrap items-start gap-3">
              {headerIcon}
              <div className="min-w-0 flex-1 basis-48">
                <h1 className="flex min-w-0 items-center gap-1 text-[22px] font-semibold leading-7 tracking-[-0.02em]">
                  {title ? <span className="truncate">{title}</span> : <Skeleton className="h-6 w-48" />}
                  {canChange && view === "folder" && folder && folder.id !== ROOT_ID && (
                    <IconButton label={folder.starred ? "Remove from favorites" : "Add to favorites"} icon={<Star className={folder.starred ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />}
                      size="sm" onClick={() => toggleStar(folder)} />
                  )}
                </h1>
                {subtitle ? <p className="mt-0.5 truncate text-[var(--muted)]">{subtitle}</p> : <Skeleton className="mt-1.5 h-3 w-72" />}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                {view === "trash" && canChange && <Button variant="danger" icon={<Trash2 />} disabled={items.length === 0} onClick={() => setDialog({ type: "empty" })}>Empty Trash</Button>}
                {view === "folder" && <FeedbackLink area="Workspace" />}
                {view === "folder" && !inRoot && folder && folder.id !== USERS_ID && <Menu align="end" items={headerMenu(folder)} trigger={<IconButton label="More actions" icon={<EllipsisVertical />} />} />}
                {view === "folder" && !inRoot && folder && folder.id !== USERS_ID && (
                  <Button icon={<Upload />} disabled={!canUpload} title={uploadReason ?? "Upload files into this folder, or drop them on the list"} aria-label="Upload files" onClick={() => pickFiles(folder.id)}>
                    <span className="max-sm:sr-only">Upload</span>
                  </Button>
                )}
                {canCreate && folder && (
                  <Menu align="end" items={createEntries(folder.id)} trigger={<Button variant="primary" icon={<Plus />} iconRight={<ChevronDown />}>Create</Button>} />
                )}
              </div>
            </div>
          </header>

          {view === "folder" && (
            <FilterBar filters={filters} owners={current?.owners ?? []} onChange={setFilters}>
              <SearchInput value={filters.q} onValueChange={(q) => setFilters({ ...filters, q })} placeholder="Search this folder" aria-label="Search this folder" wrapperClassName="min-w-[160px] max-w-[320px] flex-1 basis-[200px]" />
            </FilterBar>
          )}

          {error && !unavailable && <div className="mt-2"><ErrorBanner message={error} onRetry={() => { setError(null); load(); }} onDismiss={() => setError(null)} /></div>}

          {unavailable ? <div className="mt-3 flex min-h-0 flex-1 items-center justify-center"><ItemUnavailable status={unavailable} what="folder" /></div> : (
          <div className="mt-3 flex min-h-0 flex-1 flex-col">
            <BrowserTable view={view} folder={folder} home={home} privateMode={privateMode} items={items} recursive={recursive} loading={loading} error={error}
              readOnly={!canChange} filtered={filtered} onResetFilters={() => setFilters(NO_FILTERS)} sort={sort} order={order} onSort={sortBy}
              selected={selected} onSelect={setSelected} detailsId={detailsId} menuFor={entriesFor}
              onOpen={(n) => router.push(hrefFor(n))} hrefFor={hrefFor} onToggleStar={toggleStar}
              onShowDetails={(n) => setDetailsId(detailsId === n.id ? null : n.id)} onRename={(n) => setDialog({ type: "rename", node: n })}
              onTrash={trashNodes} onMove={(nodes) => setDialog({ type: "move", nodes })}
              onDragStart={setDragging} onDragEnd={() => setDragging([])} canDrop={dnd.canDrop} onDropOn={dnd.onDrop} />
          </div>
          )}
        </section>
        {detailsNode && <BrowserDetails node={detailsNode} href={hrefFor(detailsNode)} menuFor={(n) => entriesFor(n, true)} onClose={() => setDetailsId(null)} onToggleStar={canChange ? toggleStar : undefined} />}
      </div>

      {dialog?.type === "folder" && (
        <NameDialog title="New folder" action="Create" onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            const parent = dialog.parentId;
            await api("/api/workspace/nodes", jsonInit("POST", { parent_id: parent, name, kind: "folder" }, true));
            toast.success(`Folder "${name}" created`);
            setDialog(null);
            if (parent === openId) await load(); else router.push(`/workspace?f=${parent}`);
          }} />
      )}
      {dialog?.type === "file" && (
        <NameDialog title="New file" action="Create" onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            const created = await createFile(dialog.parentId, name);
            toast.success(`File "${name}" created`);
            setDialog(null);
            router.push(hrefOf(created));
          }} />
      )}
      {dialog?.type === "import" && (
        <ImportDialog parentId={dialog.parentId} onClose={() => setDialog(null)}
          onImported={(r) => { setDialog(null); router.push(`/workspace/notebook/${r.node.id}`); }} />
      )}
      {dialog?.type === "rename" && (
        <NameDialog title={`Rename ${dialog.node.kind}`} initial={dialog.node.name} action="Rename" onClose={() => setDialog(null)}
          onSubmit={async (name) => { await patchNode(dialog.node, { name }, true); toast.success(`Renamed to "${name}"`); setDialog(null); await load(); }} />
      )}
      {dialog?.type === "move" && (
        <MoveDialog nodes={dialog.nodes} tree={tree} onClose={() => setDialog(null)} onFolderCreated={load}
          onMove={async (parent) => { await moveNodes(dialog.nodes, parent, true); setDialog(null); await load(); }} />
      )}
      {dialog?.type === "purge" && (
        <ConfirmDialog title="Delete permanently" action="Delete" danger onClose={() => setDialog(null)}
          onConfirm={() => run(() => api(`/api/workspace/nodes/${dialog.node.id}`, jsonInit("DELETE")), `Deleted "${dialog.node.name}"`)}>
          {dialog.node.kind === "folder" ? `${dialog.node.name} and everything inside it will` : `${dialog.node.name} will`} be deleted permanently. This cannot be undone.
        </ConfirmDialog>
      )}
      {dialog?.type === "delete-link" && (
        <ConfirmDialog title="Delete visual data prep file" action="Delete" danger onClose={() => setDialog(null)}
          onConfirm={() => run(() => api(`/api/prep/flows/${dialog.node.id}`, jsonInit("DELETE")), `Deleted "${dialog.node.name}"`)}>
          {dialog.node.name} will be deleted permanently. This cannot be undone.
        </ConfirmDialog>
      )}
      {dialog?.type === "access" && <ObjectAccessDialog open kind={dialog.node.kind} objectId={dialog.node.id} title={dialog.node.name} onClose={() => setDialog(null)} />}
      <input id={PICKER_ID} type="file" multiple hidden aria-label="Files to upload" onChange={(e) => {
        const chosen = Array.from(e.target.files ?? []);
        e.target.value = ""; // the same file can be chosen again
        if (chosen.length > 0) void uploads.start(pickParent, chosen);
      }} />
      <UploadPanel rows={uploads.rows} busy={uploads.busy} progress={uploads.progress} onReplace={() => void uploads.replace()} onDismiss={uploads.dismiss} />
      {dialog?.type === "empty" && (
        <ConfirmDialog title="Empty Trash" action="Empty Trash" danger onClose={() => setDialog(null)} onConfirm={() => run(() => api("/api/workspace/trash", jsonInit("DELETE")), "Trash emptied")}>
          Everything in the Trash that you can manage will be deleted permanently. This cannot be undone.
        </ConfirmDialog>
      )}
    </div>
  );
}
