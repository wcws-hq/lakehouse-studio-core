// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";
import type { Backup } from "./types";

/** Passphrase and confirmation inputs shared by the backup dialog and the schedule card. */
export function PassphraseFields({ passphrase, confirm, onPassphrase, onConfirm, placeholder }: {
  passphrase: string; confirm: string; onPassphrase: (v: string) => void; onConfirm: (v: string) => void; placeholder?: string;
}) {
  const short = passphrase.length > 0 && passphrase.length < 8;
  const mismatch = confirm.length > 0 && confirm !== passphrase;
  return (
    <div className="grid gap-3">
      <Field label="Passphrase" error={short ? "Use at least 8 characters." : undefined}
        hint="It is never stored. If you lose it, the backup cannot be opened by anyone.">
        <Input type="password" autoComplete="new-password" value={passphrase} placeholder={placeholder} invalid={short} onChange={(e) => onPassphrase(e.target.value)} />
      </Field>
      <Field label="Repeat the passphrase" error={mismatch ? "The passphrases do not match." : undefined}>
        <Input type="password" autoComplete="new-password" value={confirm} invalid={mismatch} onChange={(e) => onConfirm(e.target.value)} />
      </Field>
    </div>
  );
}

export default function BackupDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (b: Backup) => void }) {
  const [includeDelta, setIncludeDelta] = useState(false);
  const [includeSecrets, setIncludeSecrets] = useState(false);
  const [encrypt, setEncrypt] = useState(false);
  const [passphrase, setPassphrase] = useState("");
  const [confirm, setConfirm] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const encrypted = encrypt || includeSecrets;
  const valid = !encrypted || (passphrase.length >= 8 && passphrase === confirm);

  async function create() {
    setBusy(true);
    try {
      const b = await api<Backup>("/api/backups", { method: "POST", body: JSON.stringify({
        include_delta: includeDelta, include_secrets: includeSecrets, passphrase: encrypted ? passphrase : null, note }) });
      toast.success("Backup started");
      onCreated(b);
      onClose();
    } catch { /* the api helper already showed the failure */ }
    setBusy(false);
  }

  return (
    <Dialog title="Back up now" width={520} onClose={onClose}
      description="Takes a consistent copy of this environment while it keeps running. It is stored outside the data directory."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={create}>Start backup</Button></>}>
      <div className="grid gap-3">
        <p className="text-[var(--muted)]">Always included: the workspace databases, the SQL warehouse and the dbt project.</p>
        <p className="text-[12px] text-[var(--muted)]">
          Never included: user accounts, passwords and sign-in settings (they belong to the account and are shared by every environment), the PostgreSQL data of the managed
          cluster and Managed PostgreSQL instances (Managed PostgreSQL has its own backups), Unity Catalog and Spark managed tables, logs and other environments.
        </p>
        <Check checked={includeDelta} onChange={setIncludeDelta}>Include Delta tables, vector indexes, Git repositories, volumes and other files</Check>
        <Check checked={includeSecrets} onChange={setIncludeSecrets}>Include secrets (API keys, tokens, connection passwords)</Check>
        {includeSecrets && <p className="rounded border border-[var(--warn)] bg-[var(--warn-bg)] px-3 py-2 text-[12px]">Secrets are only stored in encrypted backups, so a passphrase is required.</p>}
        <Check checked={encrypted} disabled={includeSecrets} onChange={setEncrypt}>Encrypt the archive with a passphrase</Check>
        {encrypted && <PassphraseFields passphrase={passphrase} confirm={confirm} onPassphrase={setPassphrase} onConfirm={setConfirm} />}
        <Field label="Note (optional)">
          <Input value={note} maxLength={200} placeholder="For example: before the schema migration" onChange={(e) => setNote(e.target.value)} />
        </Field>
      </div>
    </Dialog>
  );
}
