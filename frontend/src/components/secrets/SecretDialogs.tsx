// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, Eye, EyeOff, RotateCcw, ShieldAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, Field, Input, Select, Spinner, TextArea, copyText, toast } from "@/components/shell";

export type SecretScope = "workspace" | "env" | "user";
export type SecretRow = {
  id: string; scope: SecretScope; key: string; reference: string; description: string; hint: string; current_version: number; version_count: number;
  created_at: string; created_by: string; updated_at: string; updated_by: string;
  last_used_at: string | null; last_used_by: string | null; last_used_context: string | null;
  mine: boolean; can_use: boolean; can_manage: boolean; access_entries: number;
};
type Version = { version: number; hint: string; created_at: string; created_by: string; comment: string; source: string; restored_from: number | null; current: boolean };

export const SCOPE_LABEL: Record<SecretScope, string> = { workspace: "Workspace", env: "Environment", user: "Personal" };
const SCOPE_HELP: Record<SecretScope, string> = {
  workspace: "Shared by every environment. Only administrators create these.",
  env: "This environment only.",
  user: "Yours alone, in this environment. Only you can reference it in a run.",
};
const KEY_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const MIN_VALUE = 6;
export const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : "Never");

/** Create a secret, or write a new version of one. The value is write-only: it is never shown again after saving. */
export function SecretDialog({ secret, isAdmin, onClose, onSaved }: { secret: SecretRow | null; isAdmin: boolean; onClose: () => void; onSaved: () => void }) {
  const [scope, setScope] = useState<SecretScope>(secret?.scope ?? "env");
  const [key, setKey] = useState(secret?.key ?? "");
  const [description, setDescription] = useState(secret?.description ?? "");
  const [value, setValue] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const scopes = (["env", "user", ...(isAdmin ? ["workspace"] : [])] as SecretScope[]).map((s) => ({ value: s, label: SCOPE_LABEL[s], description: SCOPE_HELP[s] }));
  const keyBad = !secret && key.trim() !== "" && !KEY_PATTERN.test(key.trim());
  const valueBad = value !== "" && value.length < MIN_VALUE;
  const valid = (secret ? true : key.trim() !== "" && value !== "") && (!secret || value !== "" || description !== secret.description) && !keyBad && !valueBad;

  async function save() {
    setBusy(true);
    try {
      if (secret) {
        await api(`/api/secrets/${secret.id}`, { method: "PATCH", body: JSON.stringify({ ...(value ? { value, comment } : {}), description }) });
        toast.success(value ? `New version of ${secret.key} saved` : `${secret.key} updated`);
      } else {
        await api("/api/secrets", { method: "POST", body: JSON.stringify({ scope, key: key.trim(), value, description }) });
        toast.success(`Secret ${key.trim()} created`);
      }
      onSaved();
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title={secret ? `Edit ${secret.key}` : "Create a secret"} width={520} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={save} loading={busy} disabled={!valid}>{secret ? "Save" : "Create"}</Button></>}>
      <div className="space-y-4">
        {!secret && <Field label="Scope" hint={SCOPE_HELP[scope]}><Select<SecretScope> value={scope} onChange={setScope} options={scopes} aria-label="Scope" className="w-full" /></Field>}
        {!secret && <Field label="Name" required error={keyBad ? "Start with a letter or digit, then use letters, digits, dots, dashes and underscores (up to 128 characters)." : undefined} hint={keyBad ? undefined : "Letters, digits, dots, dashes and underscores. Runs refer to it as a reference you can copy afterwards."}><Input value={key} invalid={keyBad} onChange={(e) => setKey(e.target.value)} wrapperClassName="w-full" autoComplete="off" /></Field>}
        <Field label={secret ? "New value" : "Value"} required={!secret} error={valueBad ? `Use at least ${MIN_VALUE} characters.` : undefined} hint={secret ? `Saved value ${secret.hint}, version ${secret.current_version}. Leave blank to keep it; a new value becomes a new version and the old ones stay.` : "At least 6 characters. Stored encrypted and never shown again."}>
          <Input type="password" value={value} invalid={valueBad} onChange={(e) => setValue(e.target.value)} wrapperClassName="w-full" autoComplete="new-password" />
        </Field>
        {secret && value && <Field label="Comment" hint="Why the value changed. Shown in the version history."><Input value={comment} onChange={(e) => setComment(e.target.value)} wrapperClassName="w-full" /></Field>}
        <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} /></Field>
      </div>
    </Dialog>
  );
}

/** Version history with rollback. A rollback writes a new version that carries the older value; nothing is deleted. */
export function VersionsDialog({ secret, onClose, onChanged }: { secret: SecretRow; onClose: () => void; onChanged: () => void }) {
  const [items, setItems] = useState<Version[] | null>(null);
  const [confirm, setConfirm] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let live = true;
    api<{ items: Version[] }>(`/api/secrets/${secret.id}/versions`).then((r) => { if (live) setItems(r.items); }).catch(() => { if (live) setItems([]); });
    return () => { live = false; };
  }, [secret.id, tick]);

  async function rollback(version: number) {
    setBusy(true);
    try {
      await api(`/api/secrets/${secret.id}/rollback`, { method: "POST", body: JSON.stringify({ version, comment: `Rolled back to version ${version}` }) });
      toast.success(`${secret.key} now uses the value of version ${version}`);
      setConfirm(null);
      setTick((t) => t + 1);
      onChanged();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title={`Versions of ${secret.key}`} width={640} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      {items === null ? <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Loading</div> : (
        <ul className="divide-y divide-[var(--line)]">
          {items.map((v) => (
            <li key={v.version} className="flex items-center gap-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-medium">Version {v.version}</span>
                  {v.current && <Badge tone="ok">Current</Badge>}
                  {v.source === "rollback" && <Badge tone="info">Restored version {v.restored_from}</Badge>}
                  <span className="mono text-[12px] text-[var(--muted)]">{v.hint}</span>
                </div>
                <div className="text-[12px] text-[var(--muted)]">{when(v.created_at)} by {v.created_by}{v.comment ? `, ${v.comment}` : ""}</div>
              </div>
              {secret.can_manage && !v.current && (confirm === v.version
                ? <div className="flex items-center gap-2"><Button size="sm" variant="primary" loading={busy} onClick={() => void rollback(v.version)}>Confirm rollback</Button><Button size="sm" onClick={() => setConfirm(null)}>Cancel</Button></div>
                : <Button size="sm" icon={<RotateCcw />} onClick={() => setConfirm(v.version)}>Roll back</Button>)}
            </li>
          ))}
        </ul>
      )}
    </Dialog>
  );
}

/** Administrator-only. Asks for a reason, which is written to the audit log with the reveal. Closing the dialog forgets the value. */
export function RevealDialog({ secret, onClose }: { secret: SecretRow; onClose: () => void }) {
  const [note, setNote] = useState("");
  const [value, setValue] = useState<string | null>(null);
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);

  async function reveal() {
    setBusy(true);
    try {
      const r = await api<{ value: string }>(`/api/secrets/${secret.id}/reveal`, { method: "POST", body: JSON.stringify({ note }) });
      setValue(r.value);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title={`Reveal ${secret.key}`} width={520} onClose={onClose}
      footer={value === null
        ? <><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={note.trim().length < 3} onClick={() => void reveal()}>Reveal value</Button></>
        : <Button onClick={onClose}>Close</Button>}>
      {value === null ? (
        <div className="space-y-3">
          <div className="flex items-start gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5 text-[var(--warn)]">
            <ShieldAlert size={16} className="mt-0.5 shrink-0" aria-hidden />
            <p>Revealing a secret is recorded in the audit log with your name and the reason below, and is limited to 5 reveals per minute. The value is shown once and forgotten when you close this dialog.</p>
          </div>
          <Field label="Reason" required><Input value={note} onChange={(e) => setNote(e.target.value)} wrapperClassName="w-full" placeholder="For example: rotating the key with the vendor" /></Field>
        </div>
      ) : (
        <div className="space-y-2">
          <div className="flex items-center gap-2">
            <Input readOnly value={shown ? value : "\u2022".repeat(Math.min(value.length, 24))} wrapperClassName="min-w-0 flex-1" className="mono" aria-label="Secret value" />
            <Button icon={shown ? <EyeOff /> : <Eye />} onClick={() => setShown(!shown)}>{shown ? "Hide" : "Show"}</Button>
            <Button icon={<Copy />} onClick={() => void copyText(value, "Secret value")}>Copy</Button>
          </div>
          <p className="text-[12px] text-[var(--muted)]">The reveal was written to the audit log.</p>
        </div>
      )}
    </Dialog>
  );
}

export function DeleteDialog({ secret, onClose, onDeleted }: { secret: SecretRow; onClose: () => void; onDeleted: () => void }) {
  const [busy, setBusy] = useState(false);
  async function remove() {
    setBusy(true);
    try {
      await api(`/api/secrets/${secret.id}`, { method: "DELETE" });
      toast.success(`Secret ${secret.key} deleted`);
      onDeleted();
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }
  return (
    <Dialog title="Delete secret" width={480} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="danger" onClick={remove} loading={busy}>Delete</Button></>}>
      <p>Delete <b>{secret.key}</b> and all {secret.version_count} versions? Jobs, apps and notebooks that refer to <span className="mono">{secret.reference}</span> fail until the secret exists again.</p>
    </Dialog>
  );
}
