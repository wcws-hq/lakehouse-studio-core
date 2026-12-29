// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { copyText, toast } from "@/components/shell";
import type { FileItem, FileRef } from "../types";
import { CloneDialog, MoveDialog, RenameDialog, TrashDialog } from "./FileDialogs";
import { fileUrl } from "./fileKit";
import { getItem, patchItem, restoreItem } from "./filesApi";

type FileActionHandlers = {
  onRenamed: (item: FileItem) => void;
  onMoved: (item: FileItem) => void;
  onTrashed: (item: FileItem) => void;
  onRestored: (item: FileItem) => void;
  onCloned: (item: FileItem) => void;
  onStarred: (item: FileItem) => void;
};

type Dialog = { type: "clone" | "rename" | "move" | "trash"; target: FileRef };
type CopyWhat = "url" | "path" | "id";

export type FileActions = {
  /** Render once, anywhere in the tree. */
  dialogs: ReactNode;
  clone: (ref: FileRef) => void;
  rename: (ref: FileRef) => void;
  move: (ref: FileRef) => void;
  trash: (ref: FileRef) => void;
  restore: (ref: FileRef) => Promise<void>;
  toggleStar: (ref: FileRef) => Promise<void>;
  copy: (ref: FileRef, what: CopyWhat) => Promise<void>;
};

const plain = (x: FileRef): FileRef => ({ kind: x.kind, id: x.id });

/**
 * Clone, rename, move, trash, restore, star and copy for workspace items. Dialogs make the real API calls and show errors inside
 * themselves; the handlers are told about each successful change so the caller can update tabs and lists.
 */
export function useFileActions(h: FileActionHandlers): FileActions {
  const handlers = useRef(h);
  useEffect(() => { handlers.current = h; });
  const [dialog, setDialog] = useState<Dialog | null>(null);

  const open = useCallback((type: Dialog["type"], target: FileRef) => setDialog({ type, target: plain(target) }), []);
  const clone = useCallback((r: FileRef) => open("clone", r), [open]);
  const rename = useCallback((r: FileRef) => open("rename", r), [open]);
  const move = useCallback((r: FileRef) => open("move", r), [open]);
  const trash = useCallback((r: FileRef) => open("trash", r), [open]);

  const restore = useCallback(async (r: FileRef) => {
    try {
      const item = await restoreItem(r);
      handlers.current.onRestored(item);
      toast.success(`Restored "${item.name}"`);
    } catch (e) { toast.error(e); }
  }, []);

  const toggleStar = useCallback(async (r: FileRef) => {
    try {
      const current = await getItem(r);
      const item = await patchItem(r, { starred: !current.starred });
      handlers.current.onStarred(item);
      toast.success(item.starred ? `Added "${item.name}" to favorites` : `Removed "${item.name}" from favorites`);
    } catch (e) { toast.error(e); }
  }, []);

  const copy = useCallback(async (r: FileRef, what: CopyWhat) => {
    try {
      const text = what === "id" ? r.id : what === "url" ? `${window.location.origin}${fileUrl(r)}` : (await getItem(r)).path;
      await copyText(text, what === "url" ? "URL" : what === "path" ? "Path" : "File ID");
    } catch (e) { toast.error(e); }
  }, []);

  const close = useCallback(() => setDialog(null), []);
  const finish = useCallback((event: "onCloned" | "onRenamed" | "onMoved" | "onTrashed", item: FileItem, said: string) => {
    setDialog(null);
    handlers.current[event](item);
    toast.success(said);
  }, []);

  const dialogs = useMemo(() => dialog && (
    dialog.type === "clone" ? <CloneDialog target={dialog.target} onClose={close} onCloned={(i) => finish("onCloned", i, `Cloned to "${i.name}"`)} />
    : dialog.type === "rename" ? <RenameDialog target={dialog.target} onClose={close} onRenamed={(i) => finish("onRenamed", i, `Renamed to "${i.name}"`)} />
    : dialog.type === "move" ? <MoveDialog target={dialog.target} onClose={close} onMoved={(i) => finish("onMoved", i, `Moved "${i.name}"`)} />
    : <TrashDialog target={dialog.target} onClose={close} onTrashed={(i) => finish("onTrashed", i, `Moved "${i.name}" to trash`)} />
  ), [dialog, close, finish]);

  return useMemo(() => ({ dialogs, clone, rename, move, trash, restore, toggleStar, copy }), [dialogs, clone, rename, move, trash, restore, toggleStar, copy]);
}
