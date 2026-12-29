// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { EllipsisVertical, KeyRound, Plus, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { PersonSelect } from "@/components/directory/PersonSelect";
import { Badge, Button, Dialog, Field, IconButton, IconTile, Input, Menu, Table, toast } from "@/components/shell";
import { ConfirmDialog, EmptyState, useFetch } from "@/components/ml/ui";
import type { Overview, VirtualKey } from "../types";
import { CopyField, PickList, fmtDate, usd } from "./ui";

export type CreatedKey = { name: string; key: string };

/** Shown once after a key is created: the server keeps only a hash. */
export function NewKeyDialog({ created, baseUrl, onClose }: { created: CreatedKey; baseUrl: string; onClose: () => void }) {
  return (
    <Dialog title="Copy your new key" onClose={onClose} footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
      <div className="space-y-3">
        <div className="flex items-start gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2">
          <TriangleAlert size={16} className="mt-0.5 shrink-0 text-[var(--warn)]" />
          <p>This is the only time the key for <strong>{created.name}</strong> is shown. The server keeps only a hash.</p>
        </div>
        <CopyField text={created.key} label="Copy key" what="Key" />
        <p className="text-[var(--muted)]">Use it as the API key with base URL <span className="mono">{baseUrl}</span>.</p>
      </div>
    </Dialog>
  );
}

export function KeyForm({ data, existing, presetModels, onClose, onSaved }: {
  data: Overview; existing: VirtualKey | null; presetModels?: string[]; onClose: () => void; onSaved: (created?: CreatedKey) => void;
}) {
  const [name, setName] = useState(existing?.name ?? "");
  const [user, setUser] = useState(existing?.owner ?? data.me);
  const [models, setModels] = useState<string[]>(existing?.models ?? presetModels ?? []);
  const [budget, setBudget] = useState(existing?.max_budget != null ? String(existing.max_budget) : "");
  const [rpm, setRpm] = useState(existing?.rpm_limit != null ? String(existing.rpm_limit) : "");
  const [tpm, setTpm] = useState(existing?.tpm_limit != null ? String(existing.tpm_limit) : "");
  const [days, setDays] = useState("");
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false); // two clicks in one frame must not mint two keys
  const num = (v: string) => (v ? Number(v) : null);

  async function save() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      if (existing) {
        await api(`/api/gateway/keys/${existing.id}`, { method: "PATCH", body: JSON.stringify({
          name: name.trim(), models, max_budget: num(budget), rpm_limit: num(rpm), tpm_limit: num(tpm), clear_budget: !budget, clear_rpm: !rpm, clear_tpm: !tpm }) });
        toast.success(`Saved ${name.trim()}`);
        onSaved();
      } else {
        const r = await api<{ name: string; key: string }>("/api/gateway/keys", { method: "POST", body: JSON.stringify({
          name: name.trim(), user, models, max_budget: num(budget), rpm_limit: num(rpm), tpm_limit: num(tpm), expires_in_days: num(days) }) });
        toast.success(`Created key ${r.name}`);
        onSaved({ name: r.name, key: r.key });
      }
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  return (
    <Dialog title={existing ? `Edit ${existing.name}` : "Create virtual key"} onClose={onClose} width={620}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={busy || !name.trim() || !user} loading={busy} onClick={save}>{existing ? "Save" : "Create key"}</Button></>}>
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-4">
          <Field label="Key name"><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="analytics-notebook" wrapperClassName="w-full" /></Field>
          <Field label="User" hint="Per-user rate limits and endpoint permissions apply to this person.">
            <PersonSelect value={user} onChange={setUser} disabled={!!existing} label="User" className="w-full" />
          </Field>
          <Field label="Budget in USD" hint="Blocks requests once spend reaches it. Local models cost $0."><Input type="number" min="0" step="0.01" value={budget} onChange={(e) => setBudget(e.target.value)} placeholder="No limit" wrapperClassName="w-full" /></Field>
          <Field label="Requests per minute"><Input type="number" min="1" step="1" value={rpm} onChange={(e) => setRpm(e.target.value)} placeholder="No limit" wrapperClassName="w-full" /></Field>
          <Field label="Tokens per minute"><Input type="number" min="1" step="1" value={tpm} onChange={(e) => setTpm(e.target.value)} placeholder="No limit" wrapperClassName="w-full" /></Field>
          {!existing && <Field label="Expires after (days)"><Input type="number" min="1" step="1" value={days} onChange={(e) => setDays(e.target.value)} placeholder="Never" wrapperClassName="w-full" /></Field>}
        </div>
        <div>
          <div className="mb-1 font-semibold">Allowed models <span className="font-normal text-[var(--muted)]">{models.length === 0 ? "(all models)" : `(${models.length} selected)`}</span></div>
          <PickList items={data.models.map((m) => ({ id: m.alias, label: m.alias, sub: m.provider_name }))} selected={models} onChange={setModels} placeholder="Filter models" />
        </div>
      </div>
    </Dialog>
  );
}

/** A new secret for an existing key: the name, user, models, budget and limits stay, the old secret stops working at once. */
function RotateKeyDialog({ item, onClose, onRotated }: { item: VirtualKey; onClose: () => void; onRotated: (created: CreatedKey) => void }) {
  const expired = !!item.expires_at && new Date(item.expires_at) < new Date();
  const [days, setDays] = useState("");
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false); // a second rotate would invalidate the secret the first one just showed

  async function rotate() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      const r = await api<{ name: string; key: string }>(`/api/gateway/keys/${item.id}/rotate`, { method: "POST", body: JSON.stringify({ expires_in_days: days ? Number(days) : null }) });
      toast.success(`Rotated ${item.name}`);
      onRotated({ name: r.name, key: r.key });
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  return (
    <Dialog title={`Rotate ${item.name}`} onClose={onClose} width={520}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={expired && !days} onClick={rotate}>Rotate key</Button></>}>
      <div className="space-y-4">
        <p>Issue a new secret for <strong>{item.name}</strong>. Apps that still send the current key fail right away, so update them with the new one. The new key is shown once.</p>
        <Field label="New expiry (days)" hint={expired ? "This key has expired. Choose how long the rotated key stays valid." : item.expires_at ? `Blank keeps the current expiry, ${fmtDate(item.expires_at)}.` : "Blank keeps it without an expiry."}>
          <Input type="number" min="1" step="1" value={days} onChange={(e) => setDays(e.target.value)} placeholder={item.expires_at && !expired ? "Keep current" : "Never"} wrapperClassName="w-full" />
        </Field>
      </div>
    </Dialog>
  );
}

export default function KeysTab({ data }: { data: Overview }) {
  const { data: keys, error, reload } = useFetch<{ items: VirtualKey[]; base_url: string }>("/api/gateway/keys", 5000);
  const [form, setForm] = useState<{ key: VirtualKey | null } | null>(null);
  const [created, setCreated] = useState<CreatedKey | null>(null);
  const [revoking, setRevoking] = useState<VirtualKey | null>(null);
  const [rotating, setRotating] = useState<VirtualKey | null>(null);

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <span className="text-[var(--muted)]">{data.direct_access
          ? "Give each person or app its own key with a model list, a spend budget and request and token limits."
          : "Direct model access is turned off for this workspace: every key is refused and none can be created or rotated until it is turned on in Security settings."}</span>
        <Button className="ml-auto" variant="primary" icon={<Plus />} disabled={data.models.length === 0 || !data.direct_access} title={!data.direct_access ? "Direct model access is turned off" : data.models.length === 0 ? "Add a model first" : undefined} onClick={() => setForm({ key: null })}>Create key</Button>
      </div>
      <Table
        rows={keys?.items ?? []} rowKey={(k) => k.id} loading={!keys && !error} error={error}
        columns={[
          { key: "name", header: "Name", width: "16%", cell: (k) => (
            <span className="flex min-w-0 items-center gap-2">
              <IconTile icon={<KeyRound />} hue={k.revoked_at ? "rose" : "amber"} size="sm" />
              <span className="truncate font-medium">{k.name}</span>
              {k.revoked_at ? <Badge tone="err">Revoked</Badge> : k.expires_at && new Date(k.expires_at) < new Date() ? <Badge tone="err">Expired</Badge> : null}
            </span>
          ) },
          { key: "user", header: "User", width: "13%", cell: (k) => k.owner },
          { key: "key", header: "Key", width: "13%", cell: (k) => <span className="mono text-[12px]">{k.key_prefix}</span> },
          { key: "models", header: "Models", width: "14%", cell: (k) => (k.models.length ? <span title={k.models.join(", ")}>{k.models.join(", ")}</span> : <span className="text-[var(--muted)]">All</span>) },
          { key: "spend", header: "Spend / budget", width: "14%", cell: (k) => (
            <span className={k.max_budget != null && k.spend >= k.max_budget ? "text-[var(--err)]" : ""}>{usd(k.spend)}<span className="text-[var(--muted)]"> / {k.max_budget != null ? usd(k.max_budget) : "no limit"}</span></span>
          ) },
          { key: "limit", header: "Rate limit", width: "12%", cell: (k) => (k.rpm_limit || k.tpm_limit ? [k.rpm_limit && `${k.rpm_limit} req/min`, k.tpm_limit && `${k.tpm_limit} tok/min`].filter(Boolean).join(", ") : <span className="text-[var(--muted)]">None</span>) },
          { key: "req", header: "Requests", width: "8%", align: "right", cell: (k) => k.requests.toLocaleString() },
          { key: "exp", header: "Expires", width: "14%", cell: (k) => (k.expires_at ? fmtDate(k.expires_at) : <span className="text-[var(--muted)]">Never</span>) },
          { key: "menu", header: <span className="sr-only">Actions</span>, width: "40px", cell: (k) => (k.revoked_at ? null : (
            <Menu align="end" trigger={<IconButton label={`Actions for ${k.name}`} size="sm" icon={<EllipsisVertical />} />} items={[
              { label: "Edit", onSelect: () => setForm({ key: k }) },
              { label: "Rotate key", onSelect: () => setRotating(k) },
              { label: "Revoke", danger: true, onSelect: () => setRevoking(k) },
            ]} />
          )) },
        ]}
        rowClassName={(k) => (k.revoked_at ? "opacity-60" : undefined)}
        empty={<EmptyState art="list" title="No virtual keys yet"
          description={`Keys you create work against ${keys?.base_url ?? "the gateway base URL"}. Each key can be limited to some models, a budget and per-minute request and token limits.`} />}
      />
      {form && <KeyForm data={data} existing={form.key} onClose={() => setForm(null)} onSaved={(c) => { setForm(null); if (c) setCreated(c); reload(); }} />}
      {created && <NewKeyDialog created={created} baseUrl={keys?.base_url ?? data.gateway.base_url} onClose={() => setCreated(null)} />}
      {rotating && <RotateKeyDialog item={rotating} onClose={() => setRotating(null)} onRotated={(c) => { setRotating(null); setCreated(c); reload(); }} />}
      {revoking && (
        <ConfirmDialog title="Revoke key" confirmLabel="Revoke" onCancel={() => setRevoking(null)}
          message={<>Revoke <strong>{revoking.name}</strong>? Requests using it fail right away. Its spend history stays in the usage view.</>}
          onConfirm={async () => { await api(`/api/gateway/keys/${revoking.id}`, { method: "DELETE" }); setRevoking(null); toast.success(`Revoked ${revoking.name}`); reload(); }} />
      )}
    </div>
  );
}
