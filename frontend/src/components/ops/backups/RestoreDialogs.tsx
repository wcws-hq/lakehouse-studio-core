// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check, fmtTime } from "@/components/admin/ui";
import { Button, Dialog, Field, Input } from "@/components/shell";
import RestoreProgress from "./RestoreProgress";
import type { Backup, RestoreJob } from "./types";

type Common = { backup: Backup; envSlug: string; envName: string; onClose: () => void; onFinished: () => void };

function PassphraseField({ backup, value, onChange }: { backup: Backup; value: string; onChange: (v: string) => void }) {
  if (!backup.encrypted) return null;
  return (
    <Field label="Passphrase" required hint="This backup is encrypted. Enter the passphrase it was made with.">
      <Input type="password" autoComplete="off" value={value} onChange={(e) => onChange(e.target.value)} />
    </Field>
  );
}

export function RestoreNewDialog({ backup, envSlug, onClose, onFinished }: Common) {
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [schedulers, setSchedulers] = useState(true);
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState<RestoreJob | null>(null);
  const [done, setDone] = useState<RestoreJob | null>(null);

  async function start() {
    setBusy(true);
    try {
      setJob(await api<RestoreJob>("/api/environments/restore-from-backup", { method: "POST", body: JSON.stringify({
        source_environment: envSlug, backup_id: backup.id, new_name: name.trim(), new_slug: slug.trim() || null, passphrase: passphrase || null, run_schedulers: schedulers }) }));
    } catch { /* the api helper already showed the failure */ }
    setBusy(false);
  }

  return (
    <Dialog title="Restore into a new environment" width={520} onClose={() => { onClose(); if (done) onFinished(); }}
      description={`Creates a separate environment from the backup of ${fmtTime(backup.created_at)}. The current environment is not touched.`}
      footer={job ? <Button onClick={() => { onClose(); if (done) onFinished(); }}>{done ? "Close" : "Hide"}</Button> : (
        <><Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={!name.trim() || (backup.encrypted && !passphrase)} onClick={start}>Restore</Button></>
      )}>
      {job ? (
        <div className="grid gap-3">
          <RestoreProgress jobId={job.id} initial={job} onFinished={setDone} />
          {done?.state === "ok" && <Link href="/settings/environments" className="text-[var(--link)] hover:underline">Open environments</Link>}
        </div>
      ) : (
        <div className="grid gap-3">
          <Field label="Name" required><Input value={name} maxLength={60} placeholder="For example: QA from last night" onChange={(e) => setName(e.target.value)} /></Field>
          <Field label="Slug (optional)" hint="Lowercase letters, digits and hyphens. Left empty, it is made from the name and cannot be changed later.">
            <Input value={slug} maxLength={31} onChange={(e) => setSlug(e.target.value.toLowerCase())} />
          </Field>
          <PassphraseField backup={backup} value={passphrase} onChange={setPassphrase} />
          <Check checked={schedulers} onChange={setSchedulers}>Run its schedulers (jobs, alerts, ingestion) as soon as it starts</Check>
          {!backup.options.include_delta && (
            <p className="text-[12px] text-[var(--muted)]">This backup has no Delta data, vector indexes, Git repositories or volumes. The new environment starts without them, and tables that read Delta data are left out.</p>
          )}
          <p className="text-[12px] text-[var(--muted)]">Creating an environment needs the account admin role, and the admin role in this environment.</p>
        </div>
      )}
    </Dialog>
  );
}

export function RestoreInPlaceDialog({ backup, envSlug, envName, onClose, onFinished }: Common) {
  const [passphrase, setPassphrase] = useState("");
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState<RestoreJob | null>(null);
  const [done, setDone] = useState<RestoreJob | null>(null);
  const matches = [envName.toLowerCase(), envSlug].includes(typed.trim().toLowerCase());
  const running = job !== null && !done;

  async function start() {
    setBusy(true);
    try {
      setJob(await api<RestoreJob>(`/api/environments/${envSlug}/restore-backup`, { method: "POST", body: JSON.stringify({
        backup_id: backup.id, passphrase: passphrase || null, confirm: typed.trim() }) }));
    } catch { /* the api helper already showed the failure */ }
    setBusy(false);
  }

  const close = () => { onClose(); if (done) onFinished(); };
  return (
    <Dialog title={`Restore ${envName} in place`} width={540} dismissOnBackdrop={!running} onClose={() => { if (!running) close(); }}
      footer={job ? <Button disabled={running} onClick={close}>Close</Button> : (
        <><Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" loading={busy} disabled={!matches || (backup.encrypted && !passphrase)} onClick={start}>Replace current data</Button></>
      )}>
      {job ? <RestoreProgress jobId={job.id} initial={job} onFinished={setDone} /> : (
        <div className="grid gap-3">
          <div className="flex gap-2 rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2.5 text-[var(--err)]">
            <TriangleAlert size={16} className="mt-0.5 shrink-0" />
            <div>
              <p className="font-semibold">The current data of {envName} will be replaced.</p>
              <p>Everything changed since {fmtTime(backup.created_at)} is lost: tables, queries, notebooks, settings and the warehouse. The environment is stopped for a few minutes and started again. Before anything is replaced, a safety backup of the current state is taken and kept in this list.</p>
            </div>
          </div>
          {!backup.options.include_secrets && (
            <p className="text-[12px] text-[var(--muted)]">This backup was made without secrets: API keys, tokens and connection passwords stored in the workspace databases are empty afterwards and must be entered again.</p>
          )}
          {!backup.options.include_delta && (
            <p className="text-[12px] text-[var(--muted)]">This backup has no Delta data, vector indexes, Git repositories or volumes: those files stay as they are now.</p>
          )}
          <PassphraseField backup={backup} value={passphrase} onChange={setPassphrase} />
          <Field label={`Type ${envName} to confirm`} required>
            <Input value={typed} autoComplete="off" placeholder={envName} onChange={(e) => setTyped(e.target.value)} />
          </Field>
        </div>
      )}
    </Dialog>
  );
}
