// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, Trash2, Webhook, Zap } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Section } from "@/components/admin/SettingsShell";
import { ConfirmDialog, Field, Modal } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Input, Table, toast, type Column } from "@/components/shell";
import { fullTime } from "./format";
import type { AppriseDestination } from "./types";

const EXAMPLES = [
  { service: "Webhook (JSON)", url: "json://host:8760/hook" },
  { service: "Slack", url: "slack://TokenA/TokenB/TokenC/#channel" },
  { service: "Discord", url: "discord://webhook_id/webhook_token" },
  { service: "ntfy", url: "ntfy://topic" },
];

function AddDialog({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try {
      await api("/api/notifications/destinations", { method: "POST", body: JSON.stringify({ name: name.trim(), url: url.trim() }) });
      toast.success(`Destination ${name.trim()} added`);
      onSaved();
      onClose();
    } catch {
      setBusy(false); // the failure is already on screen as a toast
    }
  }

  return (
    <Modal title="Add destination" onClose={onClose} width={560}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!name.trim() || !url.trim()} onClick={save}>Add destination</Button></>}>
      <Field label="Name"><Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="My phone" wrapperClassName="w-full" /></Field>
      <Field label="Apprise URL" hint="Treated as a secret. Only a masked form is shown after saving.">
        <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="json://host:port/path" spellCheck={false} autoComplete="off" wrapperClassName="w-full" />
      </Field>
      <div>
        <div className="mb-1 font-medium">Examples</div>
        <ul className="space-y-1">
          {EXAMPLES.map((x) => (
            <li key={x.url} className="flex items-baseline gap-2 text-[13px]">
              <span className="w-28 shrink-0 text-[var(--muted)]">{x.service}</span>
              <button type="button" onClick={() => setUrl(x.url)} className="mono cursor-pointer truncate text-left text-[var(--link)] hover:underline" title="Use this example">{x.url}</button>
            </li>
          ))}
        </ul>
      </div>
    </Modal>
  );
}

export default function DestinationsSection({ items, error, reload, onChanged }: { items: AppriseDestination[] | null; error: string | null; reload: () => void; onChanged: () => void }) {
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<AppriseDestination | null>(null);
  const [testing, setTesting] = useState<string | null>(null);

  async function test(d: AppriseDestination) {
    setTesting(d.id);
    try {
      const r = await api<{ ok: boolean; error?: string | null }>(`/api/notifications/destinations/${d.id}/test`, { method: "POST" });
      if (r.ok) toast.success(`Test message delivered to ${d.name}`);
      else toast.error(`${d.name}: ${r.error || "Delivery failed."}`);
    } catch (e) {
      toast.error(e);
    }
    setTesting(null);
    reload();
    onChanged();
  }

  const columns: Column<AppriseDestination>[] = [
    { key: "name", header: "Name", width: "18%", cell: (d) => <span className="font-medium">{d.name}</span> },
    { key: "service", header: "Service", width: "15%", cell: (d) => <Badge tone="violet">{d.service}</Badge> },
    { key: "url", header: "URL", width: "22%", cell: (d) => <span className="mono text-[12px]" title={d.masked}>{d.masked}</span> },
    { key: "last", header: "Last delivery", className: "whitespace-normal!", cell: (d) => (d.last_status === null ? <span className="text-[var(--muted)]">Never used</span> : (
      <div>
        <Badge tone={d.last_status === "ok" ? "ok" : "err"} dot>{d.last_status === "ok" ? "Delivered" : "Failed"}</Badge>
        <span className="ml-2 text-[12px] text-[var(--muted)]">{fullTime(d.last_attempt_at)}</span>
        {d.last_status === "failed" && d.last_error && <div className="mt-0.5 break-words text-[12px] text-[var(--err)]">{d.last_error}</div>}
      </div>
    )) },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "190px", align: "right", cell: (d) => (
      <div className="flex justify-end gap-1">
        <Button size="sm" icon={<Zap />} onClick={() => test(d)} loading={testing === d.id} aria-label={`Test ${d.name}`}>Test</Button>
        <Button size="sm" variant="danger" icon={<Trash2 />} onClick={() => setRemoving(d)} aria-label={`Delete ${d.name}`}>Delete</Button>
      </div>
    ) },
  ];
  return (
    <Section title="Your destinations" icon={<Webhook />} hue="violet" bare
      description="Send notifications to Slack, Discord, ntfy, a webhook or any other service Apprise supports. These are only used for your own notifications."
      actions={<Button variant="primary" icon={<Plus />} onClick={() => setAdding(true)}>Add destination</Button>}>
      {error && <div className="mb-3 text-[var(--err)]">{error}</div>}
      <Table columns={columns} rows={items ?? []} rowKey={(d) => d.id} loading={items === null && !error}
        empty={<EmptyState compact art="list" title="You have no destinations yet" description="Add one to get your own notifications in Slack, ntfy or a webhook." />} />
      {adding && <AddDialog onClose={() => setAdding(false)} onSaved={() => { reload(); onChanged(); }} />}
      {removing && (
        <ConfirmDialog title="Delete destination" confirmLabel="Delete" danger onClose={() => setRemoving(null)}
          body={<>Delete <b>{removing.name}</b>? Events routed to your destinations will no longer reach it.</>}
          onConfirm={async () => { await api(`/api/notifications/destinations/${removing.id}`, { method: "DELETE" }); toast.success(`Destination ${removing.name} deleted`); reload(); onChanged(); }} />
      )}
    </Section>
  );
}
