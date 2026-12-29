// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { ChevronDown, ChevronRight, Folder, GitBranch, House, Library, Star, Trash2, Users, UsersRound } from "lucide-react";
import { Skeleton, cx } from "@/components/shell";
import type { TreeFolder } from "./types";
import { GIT_ID, HOME_ID, ROOT_ID, SHARED_ID, USERS_ID, type BrowserView } from "./BrowserShared";

type Dnd = { canDrop: (targetId: string) => boolean; onDrop: (targetId: string) => void };

const FOLDER_ICON = <Folder size={16} fill="currentColor" fillOpacity={0.35} strokeWidth={1.5} className="text-[var(--accent-5)]" />;

function Row({ depth, icon, label, hint, href, id, active, expandable, open, onToggle, dnd }: {
  depth: number; icon: ReactNode; label: string; hint?: string; href: string; id: string; active: boolean; expandable: boolean; open: boolean;
  onToggle: () => void; dnd?: Dnd;
}) {
  const [over, setOver] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const droppable = !!dnd && dnd.canDrop(id);
  const leave = () => { setOver(false); clearTimeout(timer.current); };
  return (
    <div role="treeitem" aria-selected={active} aria-expanded={expandable ? open : undefined} data-tree-id={id}>
      <div
        className={cx("relative flex h-8 items-center gap-1 rounded-md pr-2 transition-colors",
          active ? "bg-[var(--nav-active)] text-[var(--accent-text)] before:absolute before:inset-y-1.5 before:left-0 before:w-0.5 before:rounded-full before:bg-[image:var(--grad-primary)] before:shadow-[0_0_8px_var(--accent)]" : "hover:bg-[var(--hover)]",
          over && "bg-[var(--selected)] outline outline-1 -outline-offset-1 outline-[var(--accent)]")}
        style={{ paddingLeft: 6 + depth * 12 }}
        onDragOver={(e) => {
          if (!droppable) return;
          e.preventDefault();
          e.dataTransfer.dropEffect = "move";
          if (!over) setOver(true);
          if (expandable && !open && !timer.current) timer.current = window.setTimeout(onToggle, 600);
        }}
        onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) { leave(); timer.current = undefined; } }}
        onDrop={(e) => { if (!droppable) return; e.preventDefault(); leave(); timer.current = undefined; dnd.onDrop(id); }}>
        <button type="button" tabIndex={-1} aria-label={open ? `Collapse ${label}` : `Expand ${label}`} onClick={onToggle}
          className={cx("flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]", !expandable && "invisible")}>
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        <Link href={href} title={hint} data-tree-link className="flex min-w-0 flex-1 items-center gap-2 leading-[18px] outline-none focus-visible:underline">
          <span className="flex shrink-0">{icon}</span>
          <span className={cx("truncate", active && "font-medium")}>{label}</span>
        </Link>
      </div>
    </div>
  );
}

function Branch({ id, depth, tree, expanded, toggle, folderId, view, dnd, hrefFor }: {
  id: string; depth: number; tree: TreeFolder[]; expanded: Set<string>; toggle: (id: string) => void; folderId: string; view: BrowserView; dnd: Dnd; hrefFor: (folderId: string) => string;
}) {
  const kids = tree.filter((f) => f.parent_id === id);
  const open = expanded.has(id);
  return (
    <>
      {open && kids.map((k) => {
        const sub = tree.some((f) => f.parent_id === k.id);
        return (
          <div key={k.id} role="group">
            <Row depth={depth} id={k.id} label={k.name} href={hrefFor(k.id)} active={view === "folder" && folderId === k.id}
              icon={FOLDER_ICON} expandable={sub} open={expanded.has(k.id)}
              onToggle={() => toggle(k.id)} dnd={dnd} />
            <Branch id={k.id} depth={depth + 1} tree={tree} expanded={expanded} toggle={toggle} folderId={folderId} view={view} dnd={dnd} hrefFor={hrefFor} />
          </div>
        );
      })}
    </>
  );
}

const NAV_ICON = { blue: "text-[var(--accent)]", violet: "text-[var(--accent-2)]", amber: "text-[var(--accent-5)]", rose: "text-[var(--accent-6)]" } as const;

/** Loading stand-in with the geometry of the tree rows. */
function TreeSkeleton() {
  return (
    <div role="status" aria-label="Loading folders" className="flex flex-col gap-1.5 px-2 pt-1">
      {[70, 52, 60, 44, 58].map((w, i) => (
        <div key={i} className="flex h-8 items-center gap-2 px-2" style={{ paddingLeft: 8 + (i % 3 === 1 ? 24 : 0) }}>
          <Skeleton className="size-4 shrink-0 rounded" />
          <Skeleton className="h-3" style={{ width: `${w}%` }} />
        </div>
      ))}
    </div>
  );
}

/** The Home / Shared / Users / Git folders / Favorites / Trash tree. Folder rows accept dragged items. `homeId` is the real id of the caller's own home, which the Home shortcut stands for. */
export function BrowserTree({ tree, loading, expanded, toggle, folderId, homeId, view, dnd, hrefFor, isAdmin }: {
  tree: TreeFolder[]; loading: boolean; expanded: Set<string>; toggle: (id: string) => void; folderId: string; homeId: string | null; view: BrowserView; dnd: Dnd; hrefFor: (folderId: string) => string; isAdmin: boolean;
}) {
  const nav = useRef<HTMLElement>(null);
  const inFolder = view === "folder";
  const hasKids = (id: string) => tree.some((f) => f.parent_id === id);
  const workspaceKids = tree.filter((f) => f.parent_id === null && f.id !== SHARED_ID && f.id !== USERS_ID && f.id !== GIT_ID);

  const keys = (e: KeyboardEvent<HTMLElement>) => {
    const links = [...(nav.current?.querySelectorAll<HTMLAnchorElement>("[data-tree-link]") ?? [])];
    const i = links.indexOf(document.activeElement as HTMLAnchorElement);
    const id = links[i]?.closest<HTMLElement>("[data-tree-id]")?.dataset.treeId;
    if (e.key === "ArrowDown") { e.preventDefault(); links[Math.min(links.length - 1, i + 1)]?.focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); links[Math.max(0, i - 1)]?.focus(); }
    else if (id && (e.key === "ArrowRight" || e.key === "ArrowLeft")) {
      const open = expanded.has(id);
      const expandable = id === ROOT_ID || hasKids(id);
      if (expandable && open === (e.key === "ArrowLeft")) { e.preventDefault(); toggle(id); }
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-1 overflow-auto bg-[var(--surface-1)] px-2 pb-3 pt-3">
      <span className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--faint)]">Workspace</span>
      {loading ? <TreeSkeleton /> : (
        <nav ref={nav} role="tree" aria-label="Workspace folders" onKeyDown={keys} className="flex flex-col gap-px">
          <Row depth={0} id={homeId ?? HOME_ID} label="Home" hint="Your own home folder" href={`/workspace?f=${HOME_ID}`} active={inFolder && (folderId === HOME_ID || folderId === homeId)} icon={<House size={16} strokeWidth={1.75} className={NAV_ICON.blue} />}
            expandable={false} open={false} onToggle={() => {}} dnd={dnd} />
          <Row depth={0} id={SHARED_ID} label="Shared" hint="Open to everyone in the workspace" href={`/workspace?f=${SHARED_ID}`} active={inFolder && folderId === SHARED_ID} icon={<Users size={16} strokeWidth={1.75} className={NAV_ICON.violet} />}
            expandable={hasKids(SHARED_ID)} open={expanded.has(SHARED_ID)} onToggle={() => toggle(SHARED_ID)} dnd={dnd} />
          <Branch id={SHARED_ID} depth={1} tree={tree} expanded={expanded} toggle={toggle} folderId={folderId} view={view} dnd={dnd} hrefFor={hrefFor} />
          <Row depth={0} id={USERS_ID} label="Users" hint={isAdmin ? "The home folder of every person" : "Your home folder"} href={`/workspace?f=${USERS_ID}`} active={inFolder && folderId === USERS_ID} icon={<UsersRound size={16} strokeWidth={1.75} className={NAV_ICON.blue} />}
            expandable={hasKids(USERS_ID)} open={expanded.has(USERS_ID)} onToggle={() => toggle(USERS_ID)} />
          <Branch id={USERS_ID} depth={1} tree={tree} expanded={expanded} toggle={toggle} folderId={folderId} view={view} dnd={dnd} hrefFor={hrefFor} />
          <Row depth={0} id={GIT_ID} label="Git folders" hint="Cloned repositories" href={`/workspace?f=${GIT_ID}`} active={inFolder && folderId === GIT_ID} icon={<GitBranch size={16} strokeWidth={1.75} className={NAV_ICON.violet} />}
            expandable={hasKids(GIT_ID)} open={expanded.has(GIT_ID)} onToggle={() => toggle(GIT_ID)} />
          <Branch id={GIT_ID} depth={1} tree={tree} expanded={expanded} toggle={toggle} folderId={folderId} view={view} dnd={dnd} hrefFor={hrefFor} />
          <Row depth={0} id={ROOT_ID} label="Workspace" href={`/workspace?f=${ROOT_ID}`} active={inFolder && folderId === ROOT_ID}
            icon={FOLDER_ICON}
            expandable={workspaceKids.length > 0} open={expanded.has(ROOT_ID)} onToggle={() => toggle(ROOT_ID)} dnd={dnd} />
          {expanded.has(ROOT_ID) && workspaceKids.map((k) => (
            <div key={k.id} role="group">
              <Row depth={1} id={k.id} label={k.name} href={`/workspace?f=${k.id}`} active={inFolder && folderId === k.id} icon={<Users size={16} strokeWidth={1.75} className={NAV_ICON.violet} />}
                expandable={hasKids(k.id)} open={expanded.has(k.id)} onToggle={() => toggle(k.id)} dnd={dnd} />
              <Branch id={k.id} depth={2} tree={tree} expanded={expanded} toggle={toggle} folderId={folderId} view={view} dnd={dnd} hrefFor={hrefFor} />
            </div>
          ))}
          {isAdmin && (
            <Row depth={0} id="all" label="All workspace items" hint="Every item in the workspace, whoever owns it" href="/workspace?view=all" active={view === "all"} icon={<Library size={16} strokeWidth={1.75} className={NAV_ICON.blue} />}
              expandable={false} open={false} onToggle={() => {}} />
          )}
          <div role="separator" className="mx-2 my-2 h-px bg-[var(--divider)]" />
          <Row depth={0} id="favorites" label="Favorites" href="/workspace?view=favorites" active={view === "favorites"} icon={<Star size={16} strokeWidth={1.75} className={NAV_ICON.amber} />}
            expandable={false} open={false} onToggle={() => {}} />
          <Row depth={0} id="trash" label="Trash" href="/workspace?view=trash" active={view === "trash"} icon={<Trash2 size={16} strokeWidth={1.75} className={NAV_ICON.rose} />}
            expandable={false} open={false} onToggle={() => {}} />
        </nav>
      )}
    </div>
  );
}
