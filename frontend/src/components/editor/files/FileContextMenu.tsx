// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Popover, MenuList, type MenuEntry } from "@/components/shell";
import { Star } from "lucide-react";
import type { FileRef } from "../types";
import { canTrash, getItem } from "./filesApi";
import type { FileActions } from "./useFileActions";

type Props = {
  target: FileRef;
  at: { x: number; y: number };
  /** Entries shown above the file actions (for example tab commands). */
  lead: MenuEntry[];
  actions: FileActions;
  onClose: () => void;
};

type Loaded = { key: string; starred: boolean } | { key: string; error: string };

/** Right-click menu for a workspace item, opened at the cursor. */
export function FileContextMenu({ target, at, lead, actions, onClose }: Props) {
  const anchor = useRef<HTMLSpanElement>(null);
  const key = `${target.kind}:${target.id}`;
  const [loaded, setLoaded] = useState<Loaded | null>(null);

  useEffect(() => {
    let live = true;
    getItem(target)
      .then((item) => { if (live) setLoaded({ key, starred: item.starred }); })
      .catch((e) => { if (live) setLoaded({ key, error: e instanceof Error ? e.message : String(e) }); });
    return () => { live = false; };
  }, [key, target]);

  const mine = loaded?.key === key ? loaded : null;
  const error = mine && "error" in mine ? mine.error : null;
  const starred = mine && "starred" in mine ? mine.starred : false;
  const pending = mine === null;

  const entries: MenuEntry[] = [...lead];
  if (lead.length > 0) entries.push({ type: "separator" });
  if (error) {
    entries.push({ type: "label", label: error });
  } else {
    if (target.kind !== "folder") entries.push({ label: "Clone...", onSelect: () => actions.clone(target) });
    entries.push(
      {
        label: "Copy URL/path",
        items: [
          { label: "Copy URL", onSelect: () => void actions.copy(target, "url") },
          { label: "Copy workspace path", onSelect: () => void actions.copy(target, "path") },
          { label: "Copy file ID", onSelect: () => void actions.copy(target, "id") },
        ],
      },
      { label: "Rename...", onSelect: () => actions.rename(target) },
      { label: "Move...", onSelect: () => actions.move(target) },
    );
    if (canTrash(target.kind)) entries.push({ label: "Move to trash", onSelect: () => actions.trash(target) });
    entries.push(
      { type: "separator" },
      { label: starred ? "Remove from favorites" : "Add to favorites", icon: <Star />, disabled: pending, onSelect: () => void actions.toggleStar(target) },
    );
  }

  return (
    <>
      <span ref={anchor} aria-hidden className="pointer-events-none fixed size-0" style={{ left: at.x, top: at.y }} />
      <Popover anchorRef={anchor} open onClose={onClose} offset={0} className="min-w-[220px] py-1">
        <MenuList items={entries} onClose={onClose} autoFocus />
      </Popover>
    </>
  );
}
