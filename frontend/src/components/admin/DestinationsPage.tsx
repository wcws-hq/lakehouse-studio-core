// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bell, Plus, Send } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, Input, Table, toast, type Column } from "@/components/shell";
import { Page, Toolbar } from "./SettingsShell";
import { ConfirmDialog, ErrorBanner, Field, fmtTime, Modal, Search, Select, useFetch, useIsAdmin } from "./ui";

export interface Destination {
  id: string;
  name: string;
  service: string;
  masked: string;
  created_at: string;
  created_by: string;
  last_status: "ok" | "failed" | null;
  last_attempt_at: string | null;
  last_error: string | null;
}

const TYPES: { value: string; label: string; example: string }[] = [
  { value: "email", label: "Email (SMTP)", example: "mailtos://user:app-password@gmail.com" },
  { value: "slack", label: "Slack", example: "slack://TokenA/TokenB/TokenC/#channel" },
  { value: "discord", label: "Discord", example: "discord://webhook_id/webhook_token" },
  { value: "ntfy", label: "ntfy", example: "ntfy://topic" },
  { value: "webhook", label: "Webhook (JSON)", example: "json://host:port/path" },
  { value: "other", label: "Other Apprise URL", example: "scheme://credentials@host" },
];

function DestinationDialog({ dest, readOnly, onClose, onSaved }: { dest: Destination | null; readOnly: boolean; onClose: () => void; onSaved: () => void }) {
  const [type, setType] = useState("email");
  const [name, setName] = useState(dest?.name ?? "");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const example = TYPES.find((t) => t.value === type)?.example ?? "";

  async function save() {
    setBusy(true);
    try {
      if (dest) await api(`/api/settings/notification-destinations/${dest.id}`, { method: "PATCH", body: JSON.stringify({ name, ...(url.trim() ? { url } : {}) }) });
      else await api("/api/settings/notification-destinations", { method: "POST", body: JSON.stringify({ name, url }) });
      toast.success(dest ? `Destination ${name} saved` : `Destination ${name} created`);
      onSaved();
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  async function test() {
    if (!dest) return;
    setBusy(true);
    try {
      const r = await api<{ ok: boolean; error: string | null }>(`/api/settings/notification-destinations/${dest.id}/test`, { method: "POST" });
      if (r.ok) toast.success("Test message delivered");
      else toast.error(r.error ?? "Test message delivery failed");
      onSaved();
    } catch (e) {
      toast.error(e);
    }
    setBusy(false);
  }

  return (
    <>
      <Modal title={dest ? "Edit destination" : "Create a new destination"} onClose={onClose}
        footer={<>
          {dest && !readOnly && <Button variant="danger" className="mr-auto" onClick={() => setConfirmDelete(true)}>Delete</Button>}
          {dest && !readOnly && <Button icon={<Send />} disabled={busy} onClick={test}>Send test</Button>}
          <Button onClick={onClose}>{readOnly ? "Close" : "Cancel"}</Button>
          {!readOnly && <Button variant="primary" loading={busy} disabled={!name.trim() || (!dest && !url.trim())} onClick={save}>{dest ? "Save" : "Create"}</Button>}
        </>}>
        {!dest && (
          <Field label="Type">
            <Select label="Type" className="w-[240px]" value={type} onChange={setType} options={TYPES.map((t) => ({ value: t.value, label: t.label }))} />
          </Field>
        )}
        {readOnly && <div className="rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2 text-[var(--accent-text)]">Only administrators can change destinations.</div>}
        <Field label="Name"><Input disabled={readOnly} value={name} onChange={(e) => setName(e.target.value)} autoFocus wrapperClassName="w-full" /></Field>
        <Field label={dest ? "New URL" : "URL"} hint={dest ? `Currently ${dest.masked}. Leave empty to keep it. The URL holds credentials and is never shown again.` : "An Apprise URL. It holds credentials, is stored on the server and is never shown again."}>
          <Input disabled={readOnly} value={url} placeholder={example} autoComplete="off" onChange={(e) => setUrl(e.target.value)} wrapperClassName="w-full" />
        </Field>
      </Modal>
      {confirmDelete && dest && (
        <ConfirmDialog title="Delete destination" confirmLabel="Delete" danger onClose={() => setConfirmDelete(false)}
          body={<>Delete <b>{dest.name}</b>? Alerts and jobs that use it stop sending to it.</>}
          onConfirm={async () => { await api(`/api/settings/notification-destinations/${dest.id}`, { method: "DELETE" }); toast.success(`Destination ${dest.name} deleted`); onSaved(); onClose(); }} />
      )}
    </>
  );
}

export default function DestinationsPage() {
  const [q, setQ] = useState("");
  const [dialog, setDialog] = useState<{ dest: Destination | null } | null>(null);
  const isAdmin = useIsAdmin();
  const list = useFetch<Destination[]>("/api/settings/notification-destinations");
  const rows = (list.data ?? []).filter((d) => `${d.name} ${d.service}`.toLowerCase().includes(q.toLowerCase()));
  const columns: Column<Destination>[] = [
    { key: "name", header: "Name", width: "30%", cell: (d) => <button type="button" className="max-w-full cursor-pointer truncate text-[var(--accent-text)] hover:underline" onClick={() => setDialog({ dest: d })}>{d.name}</button> },
    { key: "type", header: "Type", width: "20%", cell: (d) => <Badge tone="violet">{d.service}</Badge> },
    { key: "last", header: "Last delivery", cell: (d) => (d.last_status === null ? <span className="text-[var(--muted)]">Never</span> : (
      <span className="inline-flex items-center gap-2" title={d.last_error ?? undefined}>
        <Badge tone={d.last_status === "ok" ? "ok" : "err"} dot>{d.last_status === "ok" ? "Delivered" : "Failed"}</Badge>
        <span className="text-[var(--muted)]">{fmtTime(d.last_attempt_at)}</span>
      </span>
    )) },
  ];
  return (
    <Page narrow trail={[{ label: "Workspace settings" }, { label: "Notifications", href: "/settings/workspace/notifications" }]} title="Notification destinations" icon={<Bell />} iconHue="amber"
      description="Configure the destinations that will be available for your users when adding notifications to their alerts and jobs (job run events, etc).">
      {list.error && <ErrorBanner>{list.error}</ErrorBanner>}
      <Toolbar right={<Button variant="primary" icon={<Plus />} disabled={!isAdmin} title={isAdmin === false ? "Only administrators can add destinations" : undefined} onClick={() => setDialog({ dest: null })}>Add destination</Button>}>
        <Search className="w-[240px]" value={q} onChange={setQ} placeholder="Filter destinations" />
      </Toolbar>
      <Table columns={columns} rows={rows} rowKey={(d) => d.id} loading={!list.data && !list.error}
        empty={<EmptyState art={q ? "search" : "list"} title={q ? "No destination matches your filter" : "This workspace has no notification destinations"}
          description={q ? "Try a different name or clear the filter." : "Add one so alerts and jobs can reach Slack, email, a webhook and more."}
          action={!q && isAdmin ? <Button variant="primary" icon={<Plus />} onClick={() => setDialog({ dest: null })}>Add destination</Button> : undefined} />} />
      {dialog && <DestinationDialog key={dialog.dest?.id ?? "new"} dest={dialog.dest} readOnly={!isAdmin} onClose={() => setDialog(null)} onSaved={list.reload} />}
    </Page>
  );
}
