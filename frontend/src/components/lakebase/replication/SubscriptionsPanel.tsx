// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ClipboardCheck, Download, Pause, Play, RefreshCw, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import Notice from "@/components/compute/Notice";
import { Panel } from "@/components/compute/ui";
import { useAction } from "../connect/useAction";
import { NEEDS_MANAGE, useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import TypedConfirm from "../TypedConfirm";
import CutoverDialog from "./CutoverDialog";
import SubscriptionDialog from "./SubscriptionDialog";
import type { Subscription, SubscriptionList, SubscriptionState } from "./types";

const STATE: Record<SubscriptionState, { tone: BadgeTone; label: string; hint: string }> = {
  streaming: { tone: "ok", label: "Streaming", hint: "Every table is copied and changes arrive as they happen." },
  copying: { tone: "info", label: "Copying", hint: "The first copy of the tables is still running." },
  starting: { tone: "info", label: "Starting", hint: "Waiting for the apply worker to start." },
  stopped: { tone: "err", label: "Not running", hint: "It is enabled but the apply worker is not running. The PostgreSQL log says why." },
  disabled: { tone: "neutral", label: "Disabled", hint: "No changes are applied. The slot on the source holds WAL back until it is enabled or dropped." },
  detached: { tone: "warn", label: "Cut loose", hint: "A restore cut this subscription from its slot, so a copy never consumes the original's. Drop it and create it again." },
};

type Dialog = { kind: "create" } | { kind: "cutover" | "drop" | "refresh"; sub: Subscription };

/** Subscriptions of one database: tables copied in from an external PostgreSQL and kept in sync until cutover. */
export default function SubscriptionsPanel({ database, available, list, error, onRetry, onChanged }:
  { database: string; available: boolean; list: SubscriptionList | null; error: string | null; onRetry: () => void; onChanged: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [local, setLocal] = useState(false);

  const toggle = (s: Subscription) => void run(`toggle:${s.name}`, async () => {
    await api(`/api/lakebase/${lb.ref}/replication/subscriptions/${encodeURIComponent(s.name)}`, { method: "PATCH", body: JSON.stringify({ database, enabled: !s.enabled }) });
    toast.success(s.enabled ? `${s.name} disabled` : `${s.name} enabled`);
    onChanged();
  });

  const columns: Column<Subscription>[] = [
    { key: "name", header: "Subscription", width: "17%", cell: (s) => <span className="flex min-w-0 flex-col leading-4"><span className="mono truncate font-medium">{s.name}</span><span className="truncate text-[12px] text-[var(--muted)]">{s.publications.join(", ")}</span></span> },
    { key: "source", header: "Source", width: "22%", cell: (s) => <span className="flex min-w-0 flex-col leading-4"><span className="mono truncate text-[12px]" title={`${s.source.host}:${s.source.port}`}>{s.source.host}:{s.source.port}</span><span className="truncate text-[12px] text-[var(--muted)]">{s.source.database} as {s.source.user}</span></span> },
    { key: "state", header: "State", width: "13%", cell: (s) => <span title={STATE[s.state].hint}><Badge tone={STATE[s.state].tone} dot>{STATE[s.state].label}</Badge></span> },
    { key: "tables", header: "Tables ready", width: "18%", cell: (s) => (
      <span className="flex min-w-0 flex-col leading-4">
        <span className="tnum">{s.tables.ready} of {s.tables.total}</span>
        {s.tables.not_ready.length > 0 && <span className="truncate text-[12px] text-[var(--muted)]" title={s.tables.not_ready.map((t) => `${t.schema}.${t.name}: ${t.label}`).join(", ")}>{s.tables.not_ready[0].schema}.{s.tables.not_ready[0].name}: {s.tables.not_ready[0].label}</span>}
      </span>) },
    { key: "secret", header: "Password", width: "9%", cell: (s) => s.password_in_catalog ? <Badge tone="err">In the catalog</Badge> : s.passfile ? <Badge tone="ok">In a file</Badge> : <span className="text-[var(--muted)]">None</span> },
    { key: "act", header: "", align: "right", cell: (s) => (
      <span className="flex flex-wrap justify-end gap-1.5">
        <Button size="sm" icon={<ClipboardCheck />} disabled={!lb.canManage || s.detached} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog({ kind: "cutover", sub: s })}>Cutover</Button>
        <Button size="sm" icon={s.enabled ? <Pause /> : <Play />} loading={busy === `toggle:${s.name}`} disabled={!lb.canManage || s.detached || busy !== null} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => toggle(s)}>{s.enabled ? "Disable" : "Enable"}</Button>
        <Button size="sm" icon={<RefreshCw />} disabled={!lb.canManage || !s.enabled} title={lb.canManage ? (s.enabled ? undefined : "Enable it first") : NEEDS_MANAGE} onClick={() => setDialog({ kind: "refresh", sub: s })}>Refresh</Button>
        <Button size="sm" variant="danger" icon={<Trash2 />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => { setLocal(s.detached); setDialog({ kind: "drop", sub: s }); }}>Drop</Button>
      </span>) },
  ];

  const detached = (list?.items ?? []).filter((s) => s.detached);
  return (
    <Panel title="Migrate in" description={`Copy tables from another PostgreSQL into ${database} and keep them in sync until you switch over.`} bodyClassName="p-0"
      actions={<Button icon={<Download />} disabled={!lb.canManage || !available} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog({ kind: "create" })}>New subscription</Button>}>
      <div className="p-4 pb-0"><Notice tone="info">Schema changes, sequence values and foreign tables are not replicated. Create the tables here first, and move the sequences at cutover (the cutover check lists the statements).</Notice></div>
      {error && <div className="p-4"><FetchNotice error={error} stale={list != null} what="the subscriptions" onRetry={onRetry} /></div>}
      {detached.length > 0 && (
        <div className="p-4 pb-0"><Notice tone="warn">{detached.map((s) => `${s.name}${s.detached_slot ? ` (slot ${s.detached_slot} is still on the source)` : ""}`).join(", ")}: cut loose by a restore. Drop the slot on the source, drop the subscription here and create it again to reconnect.</Notice></div>
      )}
      <Table columns={columns} rows={list?.items ?? []} rowKey={(s) => s.name} loading={!list && !error} minWidth={980}
        empty={<EmptyState compact art="list" title="No subscriptions" description="Create one to migrate an existing PostgreSQL into this instance and keep it in sync until cutover." />} />
      {list?.truncated && <div className="px-4 pb-3"><Notice tone="info">Only the first subscriptions are listed.</Notice></div>}
      {dialog?.kind === "create" && <SubscriptionDialog database={database} onDone={onChanged} onClose={() => setDialog(null)} />}
      {dialog?.kind === "cutover" && <CutoverDialog database={database} name={dialog.sub.name} onClose={() => setDialog(null)} />}
      {dialog?.kind === "refresh" && (
        <ConfirmDialog title={`Refresh ${dialog.sub.name}`} confirmLabel="Refresh" onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api(`/api/lakebase/${lb.ref}/replication/subscriptions/${encodeURIComponent(dialog.sub.name)}/refresh`, { method: "POST", body: JSON.stringify({ database, copy_data: true }) });
            toast.success("Publication refreshed. New tables are copied, then followed.");
            onChanged();
          }}>
          Picks up tables that were added to the publication on the source and copies their rows. Each new table has to exist here already.
        </ConfirmDialog>
      )}
      {dialog?.kind === "drop" && (
        <TypedConfirm title={`Drop ${dialog.sub.name}`} expected={dialog.sub.name} confirmLabel="Drop subscription" onClose={() => setDialog(null)}
          onConfirm={async () => {
            const out = await api<{ dropped: boolean; slot_left_on_source: string | null }>(`/api/lakebase/${lb.ref}/replication/subscriptions/${encodeURIComponent(dialog.sub.name)}?confirm=${encodeURIComponent(dialog.sub.name)}&database=${encodeURIComponent(database)}&force_local=${local}`, { method: "DELETE" });
            toast.success(out.slot_left_on_source ? `${dialog.sub.name} dropped. Drop the slot ${out.slot_left_on_source} on the source yourself.` : `${dialog.sub.name} dropped`);
            onChanged();
          }}>
          <div className="flex flex-col gap-3">
            <p>The subscription and its slot on the source are removed, and the stored password with them. The rows already copied stay in the tables here.</p>
            {!dialog.sub.detached && (
              <label className="flex cursor-pointer items-start gap-2"><input type="checkbox" checked={local} onChange={(e) => setLocal(e.target.checked)} className="mt-0.5 size-4 accent-[var(--accent)]" />
                <span>The source is gone or cannot be reached: drop only the subscription here. Its slot stays on the source until you drop it there, and holds WAL back until then.</span></label>
            )}
          </div>
        </TypedConfirm>
      )}
    </Panel>
  );
}
