// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState, type ReactNode } from "react";
import { Button, Dialog, Input, Spinner } from "@/components/shell";
import { NameDialog } from "@/components/workspace/BrowserDialogs";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import type { FileItem, FileRef } from "../types";
import { FILE_KIND_LABEL } from "./fileKit";
import { FolderPicker, subtree } from "./FolderPicker";
import { HOME_ID, cloneItem, folderTree, getItem, patchItem, trashItem, type DetailedItem, type FolderRow } from "./filesApi";

type Loaded = { key: string; item: DetailedItem; tree: FolderRow[] } | { key: string; error: string };

/** Loads the item (and the folder tree when `withTree`) behind a dialog and shows a spinner or the load error meanwhile. */
function ItemDialog({ title, target, withTree, onClose, children }: {
  title: string; target: FileRef; withTree: boolean; onClose: () => void; children: (item: DetailedItem, tree: FolderRow[]) => ReactNode;
}) {
  const key = `${target.kind}:${target.id}`;
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  useEffect(() => {
    let live = true;
    Promise.all([getItem(target), withTree ? folderTree() : Promise.resolve<FolderRow[]>([])])
      .then(([item, tree]) => { if (live) setLoaded({ key, item, tree }); })
      .catch((e) => { if (live) setLoaded({ key, error: errorMessage(e) }); });
    return () => { live = false; };
  }, [key, target, withTree]);

  const mine = loaded?.key === key ? loaded : null;
  if (mine && "item" in mine) return <>{children(mine.item, mine.tree)}</>;
  return (
    <Dialog title={title} onClose={onClose} width={440} footer={<Button onClick={onClose}>Close</Button>}>
      {mine ? <ErrorBanner message={mine.error} /> : <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Loading...</div>}
    </Dialog>
  );
}

export function CloneDialog({ target, onClose, onCloned }: { target: FileRef; onClose: () => void; onCloned: (item: FileItem) => void }) {
  return (
    <ItemDialog title="Clone" target={target} withTree onClose={onClose}>
      {(item, tree) => <CloneForm item={item} tree={tree} onClose={onClose} onCloned={onCloned} />}
    </ItemDialog>
  );
}

function CloneForm({ item, tree, onClose, onCloned }: { item: DetailedItem; tree: FolderRow[]; onClose: () => void; onCloned: (item: FileItem) => void }) {
  const origin = item.parent_id ?? HOME_ID;
  const [name, setName] = useState(`${item.name} (copy)`);
  const [parent, setParent] = useState(origin);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try { onCloned(await cloneItem(item, { name: name.trim(), parent_id: parent })); } catch { setBusy(false); } // the failure is already a toast
  };
  return (
    <Dialog title={`Clone ${FILE_KIND_LABEL[item.kind].toLowerCase()}`} onClose={onClose} width={560} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={busy || !name.trim()} onClick={submit}>Clone</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <label className="flex flex-col gap-1">
          <span className="font-semibold">Name</span>
          <Input value={name} onChange={(e) => setName(e.target.value)} onFocus={(e) => e.target.select()} wrapperClassName="w-full"
            onKeyDown={(e) => { if (e.key === "Enter" && name.trim() && !busy) submit(); }} />
        </label>
        <span className="font-semibold">Clone to</span>
        <FolderPicker tree={tree} value={parent} onChange={setParent} current={origin} />
      </div>
    </Dialog>
  );
}

export function RenameDialog({ target, onClose, onRenamed }: { target: FileRef; onClose: () => void; onRenamed: (item: FileItem) => void }) {
  return (
    <ItemDialog title="Rename" target={target} withTree={false} onClose={onClose}>
      {(item) => (
        <NameDialog title={`Rename ${FILE_KIND_LABEL[item.kind].toLowerCase()}`} initial={item.name} action="Rename" onClose={onClose}
          onSubmit={async (name) => { onRenamed(await patchItem(item, { name }, true)); }} />
      )}
    </ItemDialog>
  );
}

export function MoveDialog({ target, onClose, onMoved }: { target: FileRef; onClose: () => void; onMoved: (item: FileItem) => void }) {
  return (
    <ItemDialog title="Move" target={target} withTree onClose={onClose}>
      {(item, tree) => <MoveForm item={item} tree={tree} onClose={onClose} onMoved={onMoved} />}
    </ItemDialog>
  );
}

function MoveForm({ item, tree, onClose, onMoved }: { item: DetailedItem; tree: FolderRow[]; onClose: () => void; onMoved: (item: FileItem) => void }) {
  const origin = item.parent_id ?? HOME_ID;
  const [parent, setParent] = useState(origin);
  const [busy, setBusy] = useState(false);
  const blocked = item.kind === "folder" ? subtree(tree, item.id) : undefined;
  const submit = async () => {
    setBusy(true);
    try { onMoved(await patchItem(item, { parent_id: parent })); } catch { setBusy(false); } // the failure is already a toast
  };
  return (
    <Dialog title={`Move "${item.name}"`} onClose={onClose} width={560} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={busy || parent === origin} onClick={submit}>Move</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <span className="font-semibold">Move to:</span>
        <FolderPicker tree={tree} value={parent} onChange={setParent} blocked={blocked} current={origin} />
      </div>
    </Dialog>
  );
}

export function TrashDialog({ target, onClose, onTrashed }: { target: FileRef; onClose: () => void; onTrashed: (item: FileItem) => void }) {
  return (
    <ItemDialog title="Move to trash" target={target} withTree={false} onClose={onClose}>
      {(item) => <TrashForm item={item} onClose={onClose} onTrashed={onTrashed} />}
    </ItemDialog>
  );
}

function TrashForm({ item, onClose, onTrashed }: { item: DetailedItem; onClose: () => void; onTrashed: (item: FileItem) => void }) {
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try { onTrashed(await trashItem(item)); } catch { setBusy(false); } // the failure is already a toast
  };
  return (
    <Dialog title="Move to trash" onClose={onClose} width={440} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="danger" disabled={busy} onClick={submit}>Move to trash</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <p>
          Move {FILE_KIND_LABEL[item.kind].toLowerCase()} <span className="font-semibold">{item.name}</span> to trash?
          {item.kind === "folder" ? " Everything inside it goes with it." : ""} You can restore it from Trash.
        </p>
      </div>
    </Dialog>
  );
}
