// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { KeyRound, Pencil, Plus, Trash2 } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, IconTile, Input, Select, Table, TextArea, toast, type Column } from "@/components/shell";
import { SecretReferencePicker } from "@/components/secrets/SecretReferencePicker";
import { ConfirmDialog } from "./Dialogs";
import type { AuthType, Credential, Meta } from "./types";
import { ErrorBox, GIT_WRITE_REASON, fullTime, get, relTime, send, useCanChangeGit, useLoad, type Loaded } from "./ui";

export const useMeta = () => useLoad("git-meta", () => get<Meta>("/meta"));
export const useCredentials = () => useLoad("git-credentials", () => get<{ items: Credential[] }>("/credentials").then((r) => r.items));

/**
 * Create or edit a credential. Secrets are write-only: when editing, the field starts empty and an empty value keeps the saved secret.
 */
export function CredentialForm({ meta, initial, onSaved, onCancel }:
  { meta: Meta; initial?: Credential; onSaved: (c: Credential) => void; onCancel: () => void }) {
  const editing = !!initial;
  const [name, setName] = useState(initial?.name ?? "");
  const [provider, setProvider] = useState(initial?.provider ?? meta.providers[0]?.id ?? "github");
  const [auth, setAuth] = useState<AuthType>(initial?.auth_type ?? "token");
  const [username, setUsername] = useState(initial?.username ?? "");
  const [host, setHost] = useState(initial?.host ?? "");
  const [knownHost, setKnownHost] = useState(initial?.known_host ?? "");
  const [secret, setSecret] = useState("");
  const [shared, setShared] = useState(initial?.shared ?? false);
  const [busy, setBusy] = useState(false);

  const prov = meta.providers.find((p) => p.id === provider);
  const generic = provider === "generic";
  const valid = name.trim() !== "" && (editing || secret.trim() !== "") && (!generic || host.trim() !== "");

  const submit = async () => {
    if (!valid || busy) return;
    setBusy(true);
    try {
      const common = { name: name.trim(), username: username.trim() || undefined, host: host.trim() || undefined };
      const saved = editing
        ? await send<Credential>("PATCH", `/credentials/${initial.id}`, { ...common, username: username.trim(), host: host.trim(), known_host: knownHost.trim(), shared, ...(secret ? { secret } : {}) })
        : await send<Credential>("POST", "/credentials", { ...common, provider, auth_type: auth, known_host: auth === "ssh" ? knownHost.trim() || undefined : undefined, shared, secret });
      onSaved(saved);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  };

  return (
    <form className="flex flex-col gap-3" autoComplete="off" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="My GitHub token" wrapperClassName="w-full" /></Field>
      <div className="flex gap-3">
        <Field label="Provider" hint={prov?.help} className="min-w-0 flex-1">
          <Select value={provider} onChange={setProvider} disabled={editing} className="w-full" options={meta.providers.map((p) => ({ value: p.id, label: p.label }))} />
        </Field>
        <Field label="Authentication" className="w-[160px] shrink-0">
          <Select value={auth} onChange={setAuth} disabled={editing} className="w-full"
            options={meta.auth_types.map((t) => ({ value: t, label: t === "token" ? "Access token" : "SSH key" }))} />
        </Field>
      </div>
      <div className="flex gap-3">
        <Field label="Username" hint={auth === "token" ? "Optional. Some providers need it with a token." : "Optional. Defaults to git."} className="min-w-0 flex-1">
          <Input value={username} onChange={(e) => setUsername(e.target.value)} wrapperClassName="w-full" autoComplete="off" />
        </Field>
        <Field label="Host" required={generic} hint={prov && !generic ? `Defaults to ${prov.host}` : undefined} className="min-w-0 flex-1">
          <Input value={host} onChange={(e) => setHost(e.target.value)} placeholder={prov?.host || "git.example.com"} wrapperClassName="w-full" autoComplete="off" />
        </Field>
      </div>
      {auth === "token" ? (
        <Field label="Access token" required={!editing}
          hint={editing ? (initial.secret.reference ? `Saved reference ${initial.secret.reference}. Leave blank to keep it.` : `Saved secret ${initial.secret.hint}. Leave blank to keep it.`)
            : "Stored on the server and never shown again. Or insert a reference to a secret with the key button, resolved whenever git runs."}>
          <Input type="password" value={secret} onChange={(e) => setSecret(e.target.value)} wrapperClassName="w-full" autoComplete="new-password" placeholder={editing ? "Unchanged" : undefined}
            trailing={<SecretReferencePicker onPick={setSecret} />} />
        </Field>
      ) : (
        <>
          <Field label="Private key" required={!editing}
            hint={editing ? `Saved key ${initial.secret.hint}. Leave blank to keep it.` : "Paste the full PEM private key, without a passphrase. Stored on the server and never shown again."}>
            <TextArea value={secret} onChange={(e) => setSecret(e.target.value)} rows={5} spellCheck={false} autoComplete="off" placeholder={editing ? "Unchanged" : "Paste an OpenSSH private key"} className="font-mono text-[12px]" />
          </Field>
          <Field label="Pinned host key" hint="Optional known_hosts line. When set, the server's host key must match it.">
            <TextArea value={knownHost} onChange={(e) => setKnownHost(e.target.value)} rows={2} spellCheck={false} className="font-mono text-[12px]" placeholder="github.com ssh-ed25519 AAAA..." />
          </Field>
        </>
      )}
      <label className="flex items-start gap-2 text-[13px]">
        <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={shared} onChange={(e) => setShared(e.target.checked)} />
        <span>Let other users attach this credential to Git folders. <span className="text-[var(--muted)]">Without this, only you and admins can use it.</span></span>
      </label>
      <div className="flex justify-end gap-2 pt-1">
        <Button onClick={onCancel} disabled={busy}>Cancel</Button>
        <Button type="submit" variant="primary" loading={busy} disabled={!valid}>{editing ? "Save changes" : "Create credential"}</Button>
      </div>
    </form>
  );
}

function CredentialDialog({ meta, initial, onSaved, onClose }: { meta: Meta; initial?: Credential; onSaved: (c: Credential) => void; onClose: () => void }) {
  return (
    <Dialog title={initial ? `Edit ${initial.name}` : "New credential"} onClose={onClose} width={560} dismissOnBackdrop={false}>
      <CredentialForm meta={meta} initial={initial} onCancel={onClose} onSaved={(c) => { onSaved(c); onClose(); }} />
    </Dialog>
  );
}

export function CredentialsPanel({ creds, meta }: { creds: Loaded<Credential[]>; meta: Meta | null }) {
  const canChange = useCanChangeGit();
  const [editing, setEditing] = useState<Credential | "new" | null>(null);
  const [removing, setRemoving] = useState<Credential | null>(null);
  const providerLabel = (id: string) => meta?.providers.find((p) => p.id === id)?.label ?? id;

  const columns: Column<Credential>[] = [
    { key: "name", header: "Name", width: "22%", cell: (c) => <span className="inline-flex max-w-full items-center gap-2.5 font-semibold"><IconTile icon={<KeyRound />} hue={c.auth_type === "ssh" ? "violet" : "blue"} size="sm" /><span className="truncate">{c.name}</span></span> },
    { key: "provider", header: "Provider", width: "13%", cell: (c) => providerLabel(c.provider) },
    { key: "auth", header: "Type", width: "12%", cell: (c) => <Badge tone={c.auth_type === "ssh" ? "violet" : "info"}>{c.auth_type === "ssh" ? "SSH key" : "Token"}</Badge> },
    { key: "username", header: "Username", width: "14%", cell: (c) => c.username || <span className="text-[var(--muted)]">None</span> },
    { key: "host", header: "Host", width: "16%", cell: (c) => c.host || <span className="text-[var(--muted)]">Default</span> },
    { key: "secret", header: "Secret", width: "11%", cell: (c) => <span className="font-mono text-[12px] text-[var(--muted)]">{c.secret.set ? c.secret.hint : "Not set"}</span> },
    { key: "created", header: "Created", width: "8%", cell: (c) => <span title={fullTime(c.created_at)}>{relTime(c.created_at)}</span> },
    {
      key: "actions", header: "", width: "72px", align: "right", cell: (c) => (
        <span className="inline-flex gap-1">
          <IconButton label={`Edit ${c.name}`} icon={<Pencil />} size="sm" disabled={!canChange} title={canChange ? undefined : GIT_WRITE_REASON} onClick={() => setEditing(c)} />
          <IconButton label={`Delete ${c.name}`} icon={<Trash2 />} size="sm" disabled={!canChange} title={canChange ? undefined : GIT_WRITE_REASON} onClick={() => setRemoving(c)} />
        </span>
      ),
    },
  ];

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-3">
        <p className="min-w-0 flex-1 text-[var(--muted)]">Credentials let Git folders clone and push to private repositories. Secrets are stored on the server and are never shown again.</p>
        <Button variant="primary" icon={<Plus />} disabled={!meta || !canChange} title={canChange ? undefined : GIT_WRITE_REASON} onClick={() => setEditing("new")}>New credential</Button>
      </div>
      <Table columns={columns} rows={creds.data ?? []} rowKey={(c) => c.id} loading={creds.loading}
        error={creds.error ? <ErrorBox onRetry={creds.reload}>{creds.error}</ErrorBox> : undefined}
        empty={<EmptyState art="data" compact title="No credentials yet" description="Public repositories can be cloned without one. Add a credential to use a private repository." />} />
      {editing && meta && (
        <CredentialDialog meta={meta} initial={editing === "new" ? undefined : editing} onClose={() => setEditing(null)}
          onSaved={(c) => { toast.success(`Credential ${c.name} saved`); creds.reload(); }} />
      )}
      {removing && (
        <ConfirmDialog title="Delete credential" action="Delete" danger onClose={() => setRemoving(null)}
          onConfirm={async () => { await send("DELETE", `/credentials/${removing.id}`); toast.success(`Credential ${removing.name} deleted`); creds.reload(); }}>
          Delete {removing.name}? Git folders that use it will no longer be able to fetch or push until you pick another credential.
        </ConfirmDialog>
      )}
    </div>
  );
}
