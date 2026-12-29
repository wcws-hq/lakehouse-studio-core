// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { RotateCw, Save } from "lucide-react";
import { api } from "@/app/lib";
import { Toggle } from "@/components/admin/ui";
import { Badge, Button, Field, Input, Skeleton, toast } from "@/components/shell";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import Notice from "@/components/compute/Notice";
import { Panel, Rows } from "@/components/compute/ui";
import { useAction } from "../connect/useAction";
import { NEEDS_MANAGE, useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import type { ReplicationStatus } from "./types";

type Limit = "max_wal_senders" | "max_replication_slots" | "max_slot_wal_keep_gb";
const LIMITS: { key: Limit; label: string; hint: string }[] = [
  { key: "max_wal_senders", label: "Most subscribers at once", hint: "Connections that can stream changes out. Needs a restart." },
  { key: "max_replication_slots", label: "Most slots", hint: "A slot remembers where each subscriber stopped. Needs a restart." },
  { key: "max_slot_wal_keep_gb", label: "Most WAL one slot may hold back (GB)", hint: "A slot nobody reads would fill the disk. Past this size the slot is invalidated instead." },
];

function Limits({ status, onChanged }: { status: ReplicationStatus; onChanged: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const [values, setValues] = useState<Record<Limit, string>>(() => Object.fromEntries(LIMITS.map((l) => [l.key, String(status.settings[l.key])])) as Record<Limit, string>);
  const bad = (k: Limit) => { const v = Number(values[k]); return !Number.isInteger(v) || v < status.bounds[k].min || v > status.bounds[k].max; };
  const dirty = LIMITS.some((l) => values[l.key] !== String(status.settings[l.key]));
  const save = () => void run("limits", async () => {
    await api(`/api/lakebase/${lb.ref}/replication/settings`, { method: "PUT", body: JSON.stringify(Object.fromEntries(LIMITS.map((l) => [l.key, Number(values[l.key])]))) });
    toast.success("Limits saved");
    onChanged();
  });
  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-[repeat(auto-fit,minmax(220px,1fr))] gap-3">
        {LIMITS.map((l) => (
          <Field key={l.key} label={l.label} hint={`${l.hint} ${status.bounds[l.key].min} to ${status.bounds[l.key].max}.`} error={bad(l.key) ? `A whole number from ${status.bounds[l.key].min} to ${status.bounds[l.key].max}.` : undefined}>
            <Input inputMode="numeric" value={values[l.key]} invalid={bad(l.key)} onChange={(e) => setValues((v) => ({ ...v, [l.key]: e.target.value }))} />
          </Field>
        ))}
      </div>
      <div><Button icon={<Save />} loading={busy === "limits"} disabled={!lb.canManage || !dirty || LIMITS.some((l) => bad(l.key)) || busy !== null} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={save}>Save limits</Button></div>
    </div>
  );
}

/** Whether this instance publishes changes. `wal_level = logical` needs a restart, which is its own confirmed step: turning publishing on only writes the setting. */
export default function ServerPanel({ status, error, onRetry, onChanged }: { status: ReplicationStatus | null; error: string | null; onRetry: () => void; onChanged: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const [confirm, setConfirm] = useState(false);

  const toggle = (publishing: boolean) => void run("publishing", async () => {
    await api(`/api/lakebase/${lb.ref}/replication/settings`, { method: "PUT", body: JSON.stringify({ publishing }) });
    toast.success(publishing ? "Publishing will start after a restart" : "Publishing will stop after a restart");
    onChanged();
  });
  const restart = async () => {
    try {
      await api(`/api/lakebase/${lb.ref}/replication/restart`, { method: "POST", body: JSON.stringify({ confirm: true }) });
    } catch (e) {
      onChanged(); // a server that did not start has had the previous settings put back: show them
      setConfirm(false);
      throw e;
    }
    toast.success("The server restarted");
    onChanged();
  };

  return (
    <Panel title="Publishing" description="Send the changes of this instance to other PostgreSQL servers with logical replication."
      actions={status?.available && status.restart_required ? <Button variant="primary" icon={<RotateCw />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setConfirm(true)}>Restart server</Button> : undefined}>
      <FetchNotice error={error} stale={status != null} what="the replication settings" onRetry={onRetry} />
      {!status && !error && <div role="status" aria-label="Loading" className="flex flex-col gap-2"><Skeleton className="h-10 w-full" /><Skeleton className="h-10 w-full" /></div>}
      {status && !status.available && <Notice tone="warn">{status.detail}</Notice>}
      {status?.available && (
        <div className="flex flex-col gap-4">
          {status.restart_required && (
            <Notice tone="warn">
              A change is waiting for a restart ({(status.pending ?? []).join(", ")}). The server is running with wal_level {status.wal_level} now, and it uses {status.settings.publishing ? "logical" : "its default"} after the restart.
              The restart is never done for you: every open connection is dropped.
            </Notice>
          )}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <Toggle checked={status.settings.publishing} disabled={!lb.canManage || busy !== null} label="Publish changes from this instance" onChange={toggle} />
            <span className="font-medium">Publish changes from this instance</span>
            {status.ready_to_publish ? <Badge tone="ok" dot>Ready to publish</Badge> : status.settings.publishing ? <Badge tone="warn" dot>Waiting for a restart</Badge> : <Badge tone="neutral">Off</Badge>}
          </div>
          <Rows rows={[["WAL level now", <span key="w" className="mono">{status.wal_level}</span>], ["Most subscribers at once", status.running?.max_wal_senders ?? "None"],
            ["Most slots", status.running?.max_replication_slots ?? "None"], ["Logical slots in use", status.logical_slots ?? 0]]} />
          <Limits key={JSON.stringify(status.settings)} status={status} onChanged={onChanged} />
          <Notice tone="info">
            <span className="font-medium">Who can subscribe. </span>{status.reach.detail}
          </Notice>
        </div>
      )}
      {confirm && (
        <ConfirmDialog title="Restart the server" confirmLabel="Restart now" danger onConfirm={restart} onClose={() => setConfirm(false)}>
          {lb.instance?.label ?? "The server"} restarts. Every open connection is dropped, and programs using the database reconnect on their own or need a retry. It takes a few seconds.
          If the server cannot start with the new settings, the previous ones are put back and it is started again.
        </ConfirmDialog>
      )}
    </Panel>
  );
}
