// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";
import { cat, send } from "./api";
import { useSubmit } from "./ui";

/** Confirmation for a destructive action: `run` does the work, a failure stays in the dialog as a toast, success calls `onDone`. */
export function ConfirmDialog({ title, message, confirmLabel = "Delete", run, onClose, onDone }: {
  title: string; message: React.ReactNode; confirmLabel?: string; run: () => Promise<void>; onClose: () => void; onDone: () => void;
}) {
  const { busy, submit } = useSubmit(async () => {
    await run();
    onDone();
  });
  return (
    <Dialog title={title} onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="danger" loading={busy} onClick={submit}>{confirmLabel}</Button>
    </>}>
      <p className="mb-2">{message}</p>
    </Dialog>
  );
}

/** Confirmation for DROP. `path` is the catalog API DELETE route. */
export function DropDialog({ title, message, path, onClose, onDone }: {
  title: string; message: string; path: string; onClose: () => void; onDone: () => void;
}) {
  return (
    <ConfirmDialog title={title} message={message} onClose={onClose} onDone={onDone}
      run={async () => { await cat(path, { method: "DELETE" }); toast.success(`Deleted ${title.replace(/^Delete /, "")}`); }} />
  );
}

/** Rename a table, view or volume; the new full name is handed to `onDone`. */
export function RenameDialog({ fqn, kind, onClose, onDone }: { fqn: string; kind: string; onClose: () => void; onDone: (newFqn: string) => void }) {
  const old = fqn.split(".").pop() ?? "";
  const [name, setName] = useState(old);
  const { busy, submit } = useSubmit(async () => {
    const renamed = await send<{ fqn: string }>("PUT", "/rename", { fqn, name });
    toast.success(`Renamed ${old} to ${name.trim()}`);
    onDone(renamed.fqn);
  });
  const ready = !!name.trim() && name.trim() !== old;
  return (
    <Dialog title={`Rename ${kind}`} onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!ready} onClick={submit}>Rename</Button>
    </>}>
      <Field label="New name" required>
        <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" onKeyDown={(e) => { if (e.key === "Enter" && ready) void submit(); }} />
      </Field>
    </Dialog>
  );
}
