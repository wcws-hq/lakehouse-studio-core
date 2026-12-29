// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, TextArea, toast } from "@/components/shell";
import type { Metastore } from "./MetastoreApi";

const NAME_RE = /^[A-Za-z][A-Za-z0-9_-]{1,62}$/;

/** Create a metastore: a new Unity Catalog server with its own storage. It starts in the background, so the list shows it as starting. */
export function MetastoreCreateDialog({ existing, onClose, onCreated }: { existing: Metastore[]; onClose: () => void; onCreated: (m: Metastore) => void }) {
  const [name, setName] = useState("");
  const [region, setRegion] = useState("local");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);

  const trimmed = name.trim();
  const problem = !trimmed ? null
    : !NAME_RE.test(trimmed) ? "Start with a letter, then use 1 to 62 letters, digits, underscores or hyphens."
    : existing.some((m) => m.name.toLowerCase() === trimmed.toLowerCase()) ? "A metastore with this name already exists."
    : null;
  const valid = trimmed !== "" && !problem && region.trim() !== "";

  async function create() {
    setBusy(true);
    try {
      const created = await api<Metastore>("/api/account/metastores", { method: "POST", body: JSON.stringify({ name: trimmed, region: region.trim(), comment: comment.trim() }) });
      toast.success(`Metastore ${created.name} created`);
      onCreated(created);
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title="Create metastore" onClose={onClose} width={520} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" disabled={!valid} loading={busy} onClick={() => void create()}>Create metastore</Button></>}>
      <form className="flex flex-col gap-4 text-[13px]" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void create(); }}>
        <p className="text-[var(--muted)]">A metastore is a Unity Catalog server that holds catalogs, schemas, tables and permissions. Attach it to workspaces to share them. It gets its own port and storage directory and starts right away.</p>
        <Field label="Name" required error={problem}>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="analytics" invalid={!!problem} disabled={busy} />
        </Field>
        <Field label="Region" required hint="Where the metastore runs. It runs on this machine, so this is a tag.">
          <Input value={region} onChange={(e) => setRegion(e.target.value)} maxLength={80} placeholder="local" disabled={busy} />
        </Field>
        <Field label="Comment"><TextArea value={comment} onChange={(e) => setComment(e.target.value)} rows={2} maxLength={500} disabled={busy} /></Field>
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}
