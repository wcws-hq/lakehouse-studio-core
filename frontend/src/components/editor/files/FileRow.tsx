// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight, EllipsisVertical, Star, Undo2 } from "lucide-react";
import { IconButton, cx } from "@/components/shell";
import type { FileItem } from "../types";
import { fileIcon } from "./fileKit";

const DRAG_TYPE = "application/x-lakehouse-file";
export const rowKey = (i: { kind: string; id: string }) => `${i.kind}:${i.id}`;

type Props = {
  item: FileItem;
  depth: number;
  /** Reserve the chevron column (tree view). */
  chevron: boolean;
  expandable: boolean;
  open: boolean;
  /** The file open in the editor. */
  active: boolean;
  /** The folder new items are created in (tree view). */
  current: boolean;
  /** Briefly marks the row a reveal landed on. */
  flash: boolean;
  tabbable: boolean;
  inTrash: boolean;
  /** Muted trailing text: the folder a search result or trashed item lives in. */
  hint: string | null;
  onToggle: () => void;
  onClick: () => void;
  onDoubleClick: () => void;
  onContext: (at: { x: number; y: number }) => void;
  onRestore: () => void;
};

export function FileRow({ item, depth, chevron, expandable, open, active, current, flash, tabbable, inTrash, hint, onToggle, onClick, onDoubleClick, onContext, onRestore }: Props) {
  return (
    <div role="treeitem" aria-selected={active} aria-expanded={expandable ? open : undefined} aria-level={depth + 1} tabIndex={tabbable ? 0 : -1} draggable={!inTrash}
      data-file-key={`${item.kind}:${item.id}`} title={inTrash && item.origin_path ? `${item.name}\n${item.origin_path}` : item.path}
      className={cx("group flex h-8 cursor-pointer items-center gap-1.5 pr-1 outline-none focus-visible:outline focus-visible:outline-1 focus-visible:-outline-offset-1 focus-visible:outline-[var(--accent)]",
        active ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)]", current && !active && "bg-[var(--nav-active)]", flash && "outline outline-1 -outline-offset-1 outline-[var(--accent)]")}
      style={{ paddingLeft: 8 + depth * 16 }}
      onClick={onClick} onDoubleClick={onDoubleClick}
      onContextMenu={(e) => { e.preventDefault(); onContext({ x: e.clientX, y: e.clientY }); }}
      onDragStart={(e) => {
        e.dataTransfer.setData(DRAG_TYPE, JSON.stringify({ kind: item.kind, id: item.id, name: item.name }));
        e.dataTransfer.effectAllowed = "copyMove";
      }}>
      {chevron && (
        <button type="button" tabIndex={-1} aria-label={open ? `Collapse ${item.name}` : `Expand ${item.name}`} onClick={(e) => { e.stopPropagation(); onToggle(); }}
          className={cx("flex size-5 shrink-0 items-center justify-center text-[var(--muted)]", !expandable && "invisible")}>
          {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
        </button>
      )}
      <span className="flex shrink-0">{fileIcon(item.kind)}</span>
      <span className="min-w-0 truncate leading-[18px]">{item.name}</span>
      {hint && <span className="min-w-0 shrink-[3] truncate text-[12px] text-[var(--muted)]">{hint}</span>}
      <span className="ml-auto flex shrink-0 items-center">
        {item.starred && !inTrash && <Star size={12} aria-label="Favorite" className="mr-1 shrink-0 fill-[var(--warn)] text-[var(--warn)]" />}
        {inTrash
          ? <IconButton label="Restore" icon={<Undo2 />} size="sm" onClick={(e) => { e.stopPropagation(); onRestore(); }} />
          : (
            <span className="hidden group-hover:flex group-focus-within:flex">
              <IconButton label="More actions" icon={<EllipsisVertical />} size="sm" tabIndex={-1}
                onClick={(e) => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); onContext({ x: r.left, y: r.bottom }); }} />
            </span>
          )}
      </span>
    </div>
  );
}
