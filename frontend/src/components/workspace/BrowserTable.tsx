// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Fragment, useCallback, useEffect, useRef, useState, type KeyboardEvent, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent } from "react";
import { ArrowDownWideNarrow, ArrowUpNarrowWide, Check, Columns3, EllipsisVertical, FolderInput, Info, Minus, Star, Trash2, X } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, Menu, MenuList, Popover, Skeleton, cx, type MenuEntry } from "@/components/shell";
import { formatBytes, formatDate } from "./ui";
import { KIND_LABEL, KIND_TONE, KindTile, OwnerChip, ROOT_ID, SHARED_ID, USERS_ID, canTrash, type BrowserNode, type BrowserView } from "./BrowserShared";
import { PrivateMark } from "./privacy";
import type { HomeFolder } from "./useHomeFolder";

type ColId = "type" | "size" | "owner" | "created_at" | "updated_at" | "location" | "trashed_at";
type ColDef = { label: string; sort?: string; width: number; cell: (n: BrowserNode, view: BrowserView) => React.ReactNode };

const parentOf = (path: string) => path.slice(0, path.lastIndexOf("/")) || "/";
const muted = (text: string) => <span className="text-[var(--muted)]" title={text}>{text}</span>;

const COLS: Record<ColId, ColDef> = {
  type: { label: "Type", sort: "kind", width: 140, cell: (n) => <Badge tone={KIND_TONE[n.kind]}>{KIND_LABEL[n.kind]}</Badge> },
  size: { label: "Size", sort: "size", width: 96, cell: (n) => muted(n.kind === "file" ? formatBytes(n.size ?? 0) : "") },
  owner: { label: "Owner", sort: "owner", width: 140, cell: (n) => <OwnerChip name={n.owner} /> },
  created_at: { label: "Created at", sort: "created_at", width: 168, cell: (n) => muted(formatDate(n.created_at)) },
  updated_at: { label: "Last updated at", sort: "updated_at", width: 168, cell: (n) => muted(formatDate(n.updated_at)) },
  location: { label: "Location", width: 240, cell: (n, view) => muted(view === "trash" ? n.origin_path ?? "" : parentOf(n.path)) },
  trashed_at: { label: "Deleted at", sort: "trashed_at", width: 168, cell: (n) => muted(formatDate(n.trashed_at)) },
};

function viewColumns(view: BrowserView, recursive: boolean): ColId[] {
  if (view === "trash") return ["type", "size", "owner", "location", "trashed_at"];
  if (view === "favorites") return ["type", "size", "owner", "location"];
  if (view === "all") return ["type", "size", "owner", "created_at", "updated_at", "location"];
  return recursive ? ["type", "size", "owner", "created_at", "updated_at", "location"] : ["type", "size", "owner", "created_at", "updated_at"];
}

const STORE = "ls-ws-columns";
/** Columns given up first when the list is too narrow for all of them (the Name column keeps at least 220px). */
const FIT_ORDER: ColId[] = ["created_at", "location", "updated_at", "owner", "size", "type"];
const FIXED_WIDTH = 32 + 32 + 220 + 40;
const BORDER = "border-b border-[var(--divider)]";
const ROW_H = "h-[var(--row-h)]";

function Checkbox({ state, label, onChange, className = "" }: { state: "on" | "off" | "mixed"; label: string; onChange: (shift: boolean) => void; className?: string }) {
  return (
    <button type="button" role="checkbox" aria-checked={state === "mixed" ? "mixed" : state === "on"} aria-label={label}
      onClick={(e) => { e.stopPropagation(); onChange(e.shiftKey); }}
      className={cx("flex size-4 shrink-0 cursor-pointer items-center justify-center rounded border transition-colors", state === "off" ? "border-[var(--control-border)] hover:border-[var(--muted)]" : "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-fg)]", className)}>
      {state === "on" && <Check size={12} strokeWidth={3} />}
      {state === "mixed" && <Minus size={12} strokeWidth={3} />}
    </button>
  );
}

type Ctx = { x: number; y: number; node: BrowserNode };

export type BrowserTableProps = {
  view: BrowserView;
  /** The folder shown and the caller's own home folder, for the wording of an empty folder. */
  folder: BrowserNode | null;
  home: HomeFolder | null;
  /** Whether workspace items are private, so empty states can say who sees what. */
  privateMode: boolean;
  items: BrowserNode[];
  recursive: boolean;
  loading: boolean;
  error: string | null;
  /** Why the list is empty when it is: a filter, or nothing there. */
  filtered: boolean;
  onResetFilters: () => void;
  sort: string;
  order: "asc" | "desc";
  onSort: (col: string) => void;
  selected: Set<string>;
  onSelect: (ids: Set<string>) => void;
  detailsId: string | null;
  menuFor: (n: BrowserNode) => MenuEntry[];
  onOpen: (n: BrowserNode) => void;
  /** Link target of a row; Git folders open the repository page instead of the plain folder view. */
  hrefFor: (n: BrowserNode) => string;
  /** A read-only role: the server refuses every change, so selecting, starring, renaming, trashing and dragging are not offered. */
  readOnly: boolean;
  onToggleStar: (n: BrowserNode) => void;
  onShowDetails: (n: BrowserNode) => void;
  onRename: (n: BrowserNode) => void;
  onTrash: (nodes: BrowserNode[]) => void;
  onMove: (nodes: BrowserNode[]) => void;
  onDragStart: (nodes: BrowserNode[]) => void;
  onDragEnd: () => void;
  canDrop: (targetId: string) => boolean;
  onDropOn: (targetId: string) => void;
};

export function BrowserTable(p: BrowserTableProps) {
  const { view, items, selected, folder, home, privateMode } = p;
  const selectable = view !== "trash" && !p.readOnly;
  const starColumn = view !== "trash" && !p.readOnly;
  const [hidden, setHidden] = useState<ColId[]>([]);
  const [widths, setWidths] = useState<Record<ColId, number>>(() => Object.fromEntries(Object.entries(COLS).map(([k, c]) => [k, c.width])) as Record<ColId, number>);
  const [ctx, setCtx] = useState<Ctx | null>(null);
  const [menuRow, setMenuRow] = useState<string | null>(null);
  const [dropId, setDropId] = useState<string | null>(null);
  const [colMenu, setColMenu] = useState(false);
  const ctxAnchor = useRef<HTMLSpanElement>(null);
  const colAnchor = useRef<HTMLSpanElement>(null);
  const rows = useRef<(HTMLDivElement | null)[]>([]);
  const scroller = useRef<HTMLDivElement>(null);
  const [avail, setAvail] = useState(Number.POSITIVE_INFINITY);
  const lastClicked = useRef<number | null>(null);

  useEffect(() => {
    try {
      const raw = localStorage.getItem(STORE);
      // eslint-disable-next-line react-hooks/set-state-in-effect
      if (raw) setHidden((JSON.parse(raw) as ColId[]).filter((c) => c in COLS));
    } catch { /* unreadable preference: keep every column */ }
  }, []);
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const watch = new ResizeObserver(([entry]) => setAvail(entry.contentRect.width));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  useEffect(() => {
    if (menuRow === null) return;
    const clear = () => setMenuRow(null);
    document.addEventListener("mousedown", clear, true);
    return () => document.removeEventListener("mousedown", clear, true);
  }, [menuRow]);

  const allCols = viewColumns(view, p.recursive);
  let cols = allCols.filter((c) => !hidden.includes(c));
  for (const c of FIT_ORDER) {
    if (cols.includes(c) && FIXED_WIDTH + cols.reduce((s, x) => s + widths[x], 0) > avail) cols = cols.filter((x) => x !== c);
  }
  const template = [selectable ? "32px" : null, starColumn ? "32px" : null, "minmax(220px,1fr)", ...cols.map((c) => `${widths[c]}px`), "40px"].filter(Boolean).join(" ");
  const minWidth = (selectable ? 32 : 0) + (starColumn ? 32 : 0) + 220 + cols.reduce((s, c) => s + widths[c], 0) + 40;

  const pickable = items.filter((n) => !n.is_root);
  const selectedNodes = items.filter((n) => selected.has(n.id));
  const anySelected = selected.size > 0;
  const allState = !anySelected ? "off" : selected.size >= pickable.length ? "on" : "mixed";

  const toggleColumn = (c: ColId) => {
    const next = hidden.includes(c) ? hidden.filter((x) => x !== c) : [...hidden, c];
    setHidden(next);
    localStorage.setItem(STORE, JSON.stringify(next));
  };

  const pick = (n: BrowserNode, index: number, shift: boolean) => {
    const next = new Set(selected);
    if (shift && lastClicked.current !== null) {
      const [a, b] = [Math.min(lastClicked.current, index), Math.max(lastClicked.current, index)];
      const on = !selected.has(n.id);
      for (const r of items.slice(a, b + 1)) if (!r.is_root) { if (on) next.add(r.id); else next.delete(r.id); }
    } else if (next.has(n.id)) next.delete(n.id);
    else next.add(n.id);
    lastClicked.current = index;
    p.onSelect(next);
  };

  const startResize = (col: ColId | "name", e: ReactPointerEvent<HTMLElement>) => {
    e.preventDefault();
    e.stopPropagation();
    const target = col === "name" ? cols[0] : col;
    if (!target) return;
    const origin = e.clientX;
    const start = widths[target];
    const sign = col === "name" ? -1 : 1;
    const move = (ev: PointerEvent) => setWidths((w) => ({ ...w, [target]: Math.max(64, Math.min(640, start + sign * (ev.clientX - origin))) }));
    const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const focusRow = useCallback((i: number) => rows.current[Math.max(0, Math.min(items.length - 1, i))]?.focus(), [items.length]);

  const rowKeys = (e: KeyboardEvent<HTMLDivElement>, n: BrowserNode, i: number) => {
    if (e.target !== e.currentTarget) return;
    const mod = e.metaKey || e.ctrlKey;
    if (e.key === "ArrowDown") { e.preventDefault(); focusRow(i + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); focusRow(i - 1); }
    else if (e.key === "Home") { e.preventDefault(); focusRow(0); }
    else if (e.key === "End") { e.preventDefault(); focusRow(items.length - 1); }
    else if (e.key === "Enter") { e.preventDefault(); p.onOpen(n); }
    else if (e.key === " " && selectable && !n.is_root) { e.preventDefault(); pick(n, i, e.shiftKey); }
    else if (e.key === "F2" && view !== "trash" && !p.readOnly && !n.is_root) { e.preventDefault(); p.onRename(n); }
    else if ((e.key === "Delete" || e.key === "Backspace") && view !== "trash" && !p.readOnly && canTrash(n.kind) && !n.is_root) {
      e.preventDefault();
      p.onTrash(selected.has(n.id) ? selectedNodes : [n]);
    } else if (mod && e.key.toLowerCase() === "a" && selectable) { e.preventDefault(); p.onSelect(new Set(pickable.map((r) => r.id))); }
    else if (e.key === "Escape" && anySelected) { e.stopPropagation(); p.onSelect(new Set()); }
  };

  const dragStart = (e: React.DragEvent, n: BrowserNode) => {
    const nodes = selected.has(n.id) ? selectedNodes : [n];
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", nodes.map((x) => x.name).join("\n"));
    p.onDragStart(nodes);
  };

  const openContext = (e: ReactMouseEvent, node: BrowserNode) => {
    if ((e.target as HTMLElement).closest("input, textarea")) return;
    e.preventDefault();
    setCtx({ x: e.clientX, y: e.clientY, node });
  };

  const sortIcon = p.order === "asc" ? <ArrowUpNarrowWide size={14} /> : <ArrowDownWideNarrow size={14} />;
  const header = (label: string, col: string | undefined, resizeId: ColId | "name") => {
    const on = col !== undefined && p.sort === col;
    return (
      <div role="columnheader" aria-sort={on ? (p.order === "asc" ? "ascending" : "descending") : undefined} className={cx("relative flex h-9 items-center px-2 text-[12px] font-semibold tracking-wide", BORDER, on ? "text-[var(--text)]" : "text-[var(--muted)]")}>
        {col ? (
          <button type="button" onClick={() => p.onSort(col)} className="flex min-w-0 flex-1 cursor-pointer items-center gap-1 text-left hover:text-[var(--text)]">
            <span className="truncate">{label}</span>
            {on && <span className="flex shrink-0 text-[var(--accent-text)]">{sortIcon}</span>}
          </button>
        ) : <span className="min-w-0 flex-1 truncate">{label}</span>}
        <span role="separator" aria-orientation="vertical" aria-label={`Resize ${label}`} onPointerDown={(e) => startResize(resizeId, e)}
          className="absolute right-0 top-2 flex h-5 w-2 cursor-col-resize touch-none justify-center"><span className="h-5 w-px bg-[var(--divider)]" /></span>
      </div>
    );
  };

  const skeleton = () => (
    <div role="status" aria-busy="true" aria-label="Loading items">
      {[56, 42, 64, 48, 38, 58, 46].map((w, i) => (
        <div key={i} className={cx("grid items-center", ROW_H)} style={{ gridTemplateColumns: template }}>
          {selectable && <span />}
          {starColumn && <span />}
          <div className={cx("flex items-center gap-2.5 px-2", ROW_H, BORDER)}>
            <Skeleton className="size-6 shrink-0 rounded-md" />
            <Skeleton className="h-3" style={{ width: `${w}%` }} />
          </div>
          {cols.map((c, ci) => (
            <div key={c} className={cx("flex items-center px-2", ROW_H, BORDER)}>
              <Skeleton className={c === "type" ? "h-5 w-16 rounded-md" : "h-3"} style={c === "type" ? undefined : { width: `${[70, 55, 80, 62][(i + ci) % 4]}%` }} />
            </div>
          ))}
          <span />
        </div>
      ))}
    </div>
  );

  const empty = () => {
    if (p.error) return null;
    if (p.loading) return skeleton();
    if (items.length > 0) return null;
    if (p.filtered) {
      return <EmptyState art="search" title="No items match your filters" description="Try a different search or clear a filter." action={<Button onClick={p.onResetFilters}>Reset filters</Button>} />;
    }
    if (view === "favorites") return <EmptyState art="list" title="No favorites yet" description="Star a folder, notebook, query or dashboard and it shows up here." />;
    if (view === "trash") return <EmptyState art="folder" title="Trash is empty" description="Items you move to the trash wait here until you restore them or delete them for good." />;
    if (view === "all") return <EmptyState art="folder" title="Nothing in the workspace yet" description="Items anyone creates show up here for workspace admins." />;
    const own = !!home && !!folder && (folder.id === home.id || folder.path.startsWith(`${home.path}/`));
    if (folder?.id === USERS_ID) return <EmptyState art="folder" title="No home folders yet" description="A home folder appears here when a person first opens the workspace." />;
    if (folder?.id === "unassigned") return <EmptyState art="folder" title="Nothing unassigned" description="Items whose creator could not be found are filed here, and only workspace admins see them." />;
    if (folder && !own && folder.path.startsWith("/Users/")) return <EmptyState art="folder" title="This folder is empty" description="It belongs to another person, and you can see it because you manage the workspace." />;
    if (folder?.id === SHARED_ID) return <EmptyState art="folder" title="Nothing in Shared yet" description="Add something with Create or move an item here, and everyone in the workspace can work on it." />;
    if (folder && home && folder.id === home.id) {
      return <EmptyState art="folder" title="Your home is empty" description={`Add a notebook, query, dashboard, file or folder with Create, or drop files here${privateMode ? "; only you and workspace admins see what you put here" : ""}.`} />;
    }
    return <EmptyState art="folder" title="This folder is empty" description={`Use Create to add a notebook, query, dashboard, file or folder, drop files here, or drag items in from another folder.${privateMode ? " Who sees what you add here depends on how this folder is shared." : ""}`} />;
  };

  const rowSelectable = (n: BrowserNode) => selectable && !n.is_root;
  const draggable = (n: BrowserNode) => view !== "trash" && !p.readOnly && !n.is_root;

  return (
    <div className="relative flex min-h-0 flex-1 flex-col gap-2" onContextMenu={(e) => { if (e.target === e.currentTarget) e.preventDefault(); }}>
      {anySelected && selectable && (
        <div role="toolbar" aria-label="Selection actions" className="flex h-10 shrink-0 items-center gap-1 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-1.5">
          <IconButton label="Clear selection" icon={<X />} tooltip={false} size="sm" onClick={() => p.onSelect(new Set())} />
          <span className="px-2 font-semibold text-[var(--accent-text)]">{selected.size} selected</span>
          <Button size="sm" icon={<FolderInput />} onClick={() => p.onMove(selectedNodes)}>Move</Button>
          <Button size="sm" variant="danger" icon={<Trash2 />} onClick={() => p.onTrash(selectedNodes)}>Move to trash</Button>
        </div>
      )}
      <div ref={scroller} className="group/tbl min-h-0 flex-1 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)]" role="table" aria-label="Workspace items" aria-rowcount={items.length + 1}>
        <div style={{ minWidth }}>
          <div role="row" className="sticky top-0 z-10 grid bg-[var(--raised)]" style={{ gridTemplateColumns: template }}>
            {selectable && (
              <div role="columnheader" className={cx("flex h-9 items-center pl-3", BORDER)}>
                <Checkbox state={allState} label="Select all" className={anySelected ? "" : "invisible group-focus-within/tbl:visible group-hover/tbl:visible"}
                  onChange={() => p.onSelect(allState === "on" || anySelected ? new Set() : new Set(pickable.map((r) => r.id)))} />
              </div>
            )}
            {starColumn && <div role="columnheader" aria-label="Favorite" className={cx("h-9", BORDER)} />}
            {header("Name", "name", "name")}
            {cols.map((c) => <Fragment key={c}>{header(COLS[c].label, COLS[c].sort, c)}</Fragment>)}
            <div role="columnheader" className={cx("flex h-9 items-center justify-center", BORDER)}>
              <span ref={colAnchor} className="inline-flex">
                <IconButton label="Select columns" icon={<Columns3 />} size="sm" active={colMenu} onClick={() => setColMenu((o) => !o)} />
              </span>
              <Popover anchorRef={colAnchor} open={colMenu} onClose={() => setColMenu(false)} align="end" className="p-1" style={{ minWidth: 200 }}>
                <div role="menu" aria-label="Columns">
                  {allCols.map((c) => (
                    <button key={c} type="button" role="menuitemcheckbox" aria-checked={!hidden.includes(c)} onClick={() => toggleColumn(c)}
                      className="flex h-8 w-full cursor-pointer items-center gap-2 rounded-md px-2.5 text-left hover:bg-[var(--hover)]">
                      <span className="flex w-4 text-[var(--accent-text)]">{!hidden.includes(c) && <Check size={16} />}</span>
                      {COLS[c].label}
                    </button>
                  ))}
                </div>
              </Popover>
            </div>
          </div>

          {items.map((n, i) => {
            const isSel = selected.has(n.id);
            const dropping = dropId === n.id;
            const showBox = rowSelectable(n);
            return (
              <div key={n.id} ref={(el) => { rows.current[i] = el; }} role="row" tabIndex={0} aria-selected={showBox ? isSel : undefined} aria-rowindex={i + 2}
                draggable={draggable(n)} onDragStart={(e) => dragStart(e, n)} onDragEnd={() => { setDropId(null); p.onDragEnd(); }}
                onDragOver={(e) => { if (n.kind === "folder" && p.canDrop(n.id)) { e.preventDefault(); e.dataTransfer.dropEffect = "move"; if (dropId !== n.id) setDropId(n.id); } }}
                onDragLeave={(e) => { if (dropping && !e.currentTarget.contains(e.relatedTarget as Node | null)) setDropId(null); }}
                onDrop={(e) => { if (n.kind === "folder" && p.canDrop(n.id)) { e.preventDefault(); setDropId(null); p.onDropOn(n.id); } }}
                onDoubleClick={(e) => { if (view !== "trash" && !(e.target as HTMLElement).closest("button, a, input")) p.onOpen(n); }}
                onContextMenu={(e) => openContext(e, n)} onKeyDown={(e) => rowKeys(e, n, i)}
                className={cx("group grid outline-none transition-colors focus-visible:shadow-[inset_0_0_0_2px_var(--focus)]",
                  isSel ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)]",
                  dropping && "bg-[var(--selected)] outline outline-1 -outline-offset-1 outline-[var(--accent)]")}
                style={{ gridTemplateColumns: template }}>
                {selectable && (
                  <div role="cell" className={cx("flex items-center pl-3", ROW_H, BORDER)}>
                    {showBox && (
                      <Checkbox state={isSel ? "on" : "off"} label={`Select ${n.name}`} onChange={(shift) => pick(n, i, shift)}
                        className={anySelected ? "" : "invisible group-focus-within:visible group-hover:visible"} />
                    )}
                  </div>
                )}
                {starColumn && (
                  <div role="cell" className={cx("flex items-center px-1", ROW_H, BORDER)}>
                    {n.id !== ROOT_ID && (
                      <button type="button" aria-label={n.starred ? `Remove ${n.name} from favorites` : `Add ${n.name} to favorites`} aria-pressed={n.starred}
                        onClick={() => p.onToggleStar(n)}
                        className={cx("flex size-6 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]", !n.starred && "invisible group-focus-within:visible group-hover:visible")}>
                        <Star size={15} strokeWidth={1.75} className={n.starred ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />
                      </button>
                    )}
                  </div>
                )}
                <div role="cell" className={cx("flex min-w-0 items-center gap-2.5 px-2", ROW_H, BORDER)}>
                  <KindTile kind={n.kind} size="sm" />
                  {view === "trash" ? <span className="truncate font-medium">{n.name || "Untitled"}</span> : (
                    <Link href={p.hrefFor(n)} draggable={false} className="truncate font-medium text-[var(--text)] hover:text-[var(--accent-text)] hover:underline">{n.name || "Untitled"}</Link>
                  )}
                  {n.private && <PrivateMark />}
                  {view !== "trash" && (
                    <button type="button" aria-label={`View details of ${n.name}`} onClick={() => p.onShowDetails(n)}
                      className={cx("flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:text-[var(--text)]", p.detailsId === n.id ? "text-[var(--accent-text)]" : "invisible group-focus-within:visible group-hover:visible")}>
                      <Info size={14} />
                    </button>
                  )}
                </div>
                {cols.map((c) => (
                  <div key={c} role="cell" className={cx("flex min-w-0 items-center truncate px-2", ROW_H, BORDER)}>{COLS[c].cell(n, view)}</div>
                ))}
                <div role="cell" className={cx("flex items-center justify-center", ROW_H, BORDER)}>
                  <Menu align="end" items={p.menuFor(n)} trigger={
                    <IconButton label={`Actions for ${n.name}`} icon={<EllipsisVertical />} size="sm" tooltip={false} onClick={() => setMenuRow(n.id)}
                      className={menuRow === n.id ? "" : "invisible group-focus-within:visible group-hover:visible"} />
                  } />
                </div>
              </div>
            );
          })}
          {empty()}
        </div>
      </div>
      <span ref={ctxAnchor} aria-hidden className="pointer-events-none fixed size-0" style={{ left: ctx?.x ?? 0, top: ctx?.y ?? 0 }} />
      <Popover anchorRef={ctxAnchor} open={ctx !== null} onClose={() => setCtx(null)} offset={0} style={{ minWidth: 220 }}>
        {ctx && <MenuList items={p.menuFor(ctx.node)} onClose={() => setCtx(null)} autoFocus />}
      </Popover>
    </div>
  );
}
