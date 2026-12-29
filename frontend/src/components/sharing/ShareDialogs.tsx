// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, TextArea, toast } from "@/components/shell";
import { send, type Share } from "./api";

const NAME_HINT = "Letters, digits, underscores and hyphens.";

/** Create a share (`share` undefined) or change the name and comment of one. */
export function ShareDialog({ share, onClose, onDone }: { share?: Share; onClose: () => void; onDone: (s: Share) => void }) {
  const [name, setName] = useState(share?.name ?? "");
  const [comment, setComment] = useState(share?.comment ?? "");
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try {
      const saved = share
        ? await send<Share>("PATCH", `/shares/${share.id}`, { name: name.trim(), comment })
        : await send<Share>("POST", "/shares", { name: name.trim(), comment });
      toast.success(share ? `Saved ${saved.name}` : `Created share ${saved.name}`);
      onDone(saved);
    } catch {
      setBusy(false);
    }
  }
  return (
    <Dialog title={share ? "Edit share" : "Create a share"} description="A share groups the tables you offer to recipients." onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!name.trim()} onClick={save}>{share ? "Save" : "Create"}</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Field label="Name" required hint={NAME_HINT}><Input autoFocus value={name} maxLength={128} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
        <Field label="Comment"><TextArea value={comment} maxLength={2000} onChange={(e) => setComment(e.target.value)} rows={3} /></Field>
      </div>
    </Dialog>
  );
}
