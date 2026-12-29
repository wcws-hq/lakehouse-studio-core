// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, Webhook } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Toggle } from "@/components/admin/ui";
import { Toolbar } from "@/components/admin/SettingsShell";
import { Badge, Button, EmptyState, StatusDot, Table, toast, type Column } from "@/components/shell";
import SecretDialog from "./SecretDialog";
import SubscriptionDialog from "./SubscriptionDialog";
import SubscriptionDrawer from "./SubscriptionDrawer";
import { fmtShort, WEBHOOKS_API, type Subscription } from "./types";

function dotTone(s: Subscription) {
  if (!s.enabled) return "neutral" as const;
  if (s.last_status === "failed") return "err" as const;
  if (s.last_status === "succeeded") return "ok" as const;
  return "info" as const;
}

function EventBadges({ events }: { events: string[] }) {
  return (
    <span className="flex items-center gap-1.5">
      <Badge tone="violet" className="mono min-w-0 max-w-[170px] truncate">{events[0]}</Badge>
      {events.length > 1 && <span className="shrink-0 text-[12px] text-[var(--muted)]" title={events.join(", ")}>+{events.length - 1} more</span>}
    </span>
  );
}

export default function SubscriptionsTab({ subscriptions, reload }: { subscriptions: Subscription[] | null; reload: () => void }) {
  const [creating, setCreating] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [created, setCreated] = useState<{ name: string; secret: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const rows = subscriptions ?? [];

  async function setEnabled(s: Subscription, enabled: boolean) {
    setBusy(s.id);
    try {
      await api(`${WEBHOOKS_API}/subscriptions/${s.id}`, { method: "PATCH", body: JSON.stringify({ enabled }) });
      toast.success(`Webhook ${s.name} ${enabled ? "enabled" : "disabled"}`);
      reload();
    } catch { /* the api helper already showed the failure */ }
    setBusy(null);
  }

  const columns: Column<Subscription>[] = [
    { key: "name", header: "Name", width: "34%", cell: (s) => (
      <div className="min-w-0">
        <span className="flex items-center gap-2">
          <StatusDot tone={dotTone(s)} title={s.enabled ? (s.last_status ?? "No delivery yet") : "Disabled"} />
          <button type="button" className="min-w-0 cursor-pointer truncate text-left font-semibold text-[var(--accent-text)] hover:underline" onClick={(e) => { e.stopPropagation(); setOpen(s.id); }}>{s.name}</button>
        </span>
        <div className="mono ml-4 truncate text-[12px] text-[var(--muted)]" title={s.description ? `${s.url}\n${s.description}` : s.url}>{s.host}{s.description ? ` · ${s.description}` : ""}</div>
      </div>
    ) },
    { key: "events", header: "Events", width: "22%", cell: (s) => <EventBadges events={s.events} /> },
    { key: "last", header: "Last delivery", width: "28%", cell: (s) => (
      <span className="flex items-center gap-1.5" title={s.last_error ?? undefined}>
        {s.last_status === null ? <span className="text-[var(--muted)]">Never</span> : (
          <Badge tone={s.last_status === "succeeded" ? "ok" : "err"} dot>{s.last_status === "succeeded" ? "Delivered" : "Failed"}{s.last_status_code ? ` ${s.last_status_code}` : ""}</Badge>
        )}
        {s.queued > 0 && <Badge tone="info">{s.queued} queued</Badge>}
        {s.dead > 0 && <Badge tone="err">{s.dead} dead</Badge>}
        {s.last_status !== null && s.queued === 0 && s.dead === 0 && <span className="truncate text-[12px] text-[var(--muted)]">{fmtShort(s.last_attempt_at)}</span>}
      </span>
    ) },
    { key: "enabled", className: "sticky right-0 bg-[var(--bg)] shadow-[-14px_0_12px_-8px_var(--bg)]", header: "Enabled", width: "104px", cell: (s) => (
      <span onClick={(e) => e.stopPropagation()}><Toggle checked={s.enabled} disabled={busy === s.id} label={`Enable ${s.name}`} onChange={(v) => void setEnabled(s, v)} /></span>
    ) },
  ];

  return (
    <div>
      <Toolbar right={<Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>Add webhook</Button>}>
        <span className="text-[13px] font-semibold">{subscriptions === null ? "Loading webhooks" : `${rows.length} ${rows.length === 1 ? "webhook" : "webhooks"}`}</span>
      </Toolbar>
      <Table className="[&_table]:min-w-[640px]" columns={columns} rows={rows} rowKey={(s) => s.id} loading={subscriptions === null} onRowClick={(s) => setOpen(s.id)}
        empty={
          <EmptyState art="list" title="No webhooks yet"
            description="A webhook sends a signed JSON request to your URL when a job fails, a backup finishes, someone creates a token, or any other event you choose. Failed deliveries are retried and, if they never succeed, kept as dead letters."
            action={<Button variant="primary" icon={<Webhook />} onClick={() => setCreating(true)}>Add the first webhook</Button>} />
        } />
      {creating && <SubscriptionDialog sub={null} onClose={() => setCreating(false)} onSaved={reload}
        onCreated={(s, secret) => { setCreating(false); setCreated({ name: s.name, secret }); }} />}
      {created && <SecretDialog name={created.name} secret={created.secret} rotated={false} onClose={() => setCreated(null)} />}
      {open && <SubscriptionDrawer key={open} id={open} onClose={() => setOpen(null)} onChanged={reload} />}
    </div>
  );
}
