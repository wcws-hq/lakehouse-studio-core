// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { fmtBytes } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { Panel } from "@/components/compute/ui";
import { NEEDS_MANAGE, useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import TypedConfirm from "../TypedConfirm";
import type { Slot, SlotList } from "./types";

const WAL_STATUS: Record<string, { tone: BadgeTone; label: string }> = {
  reserved: { tone: "ok", label: "Within limits" },
  extended: { tone: "warn", label: "Holding extra WAL" },
  unreserved: { tone: "warn", label: "About to be lost" },
  lost: { tone: "err", label: "Lost" },
};

/** Replication slots of the server. An inactive slot holds WAL back until its reader returns or the slot is dropped. */
export default function SlotsPanel({ list, error, onRetry, onChanged }: { list: SlotList | null; error: string | null; onRetry: () => void; onChanged: () => void }) {
  const lb = useInstance();
  const [drop, setDrop] = useState<Slot | null>(null);
  const columns: Column<Slot>[] = [
    { key: "name", header: "Slot", width: "22%", cell: (s) => <span className="mono font-medium">{s.name}</span> },
    { key: "kind", header: "Kind", width: "16%", cell: (s) => <span>{s.type === "logical" ? `Logical${s.plugin ? `, ${s.plugin}` : ""}` : "Physical"}{s.database ? <span className="text-[var(--muted)]"> in {s.database}</span> : null}</span> },
    { key: "state", header: "Reader", width: "14%", cell: (s) => s.active ? <Badge tone="ok" dot>Connected</Badge> : <Badge tone="warn" dot>Not connected</Badge> },
    { key: "wal", header: "WAL", width: "16%", cell: (s) => { const w = WAL_STATUS[s.wal_status ?? ""]; return w ? <Badge tone={w.tone}>{w.label}</Badge> : <span className="text-[var(--muted)]">None</span>; } },
    { key: "lag", header: "Behind", width: "12%", cell: (s) => <span className="tnum">{s.lag_bytes == null ? "None" : fmtBytes(s.lag_bytes)}</span> },
    { key: "act", header: "", align: "right", cell: (s) => <Button size="sm" variant="danger" icon={<Trash2 />} disabled={!lb.canManage || s.active} title={lb.canManage ? (s.active ? "Stop its reader first" : undefined) : NEEDS_MANAGE} onClick={() => setDrop(s)}>Drop</Button> },
  ];
  return (
    <Panel title="Slots" description="Each slot remembers how far one subscriber has read." bodyClassName="p-0">
      {error && <div className="p-4"><FetchNotice error={error} stale={list != null} what="the slots" onRetry={onRetry} /></div>}
      {list?.items.some((s) => !s.active && s.type === "logical") && (
        <div className="p-4 pb-0"><Notice tone="warn">A slot with no reader keeps WAL on disk until it is dropped. Drop the ones nobody uses.</Notice></div>
      )}
      <Table columns={columns} rows={list?.items ?? []} rowKey={(s) => s.name} loading={!list && !error} minWidth={760}
        empty={<EmptyState compact art="list" title="No slots" description="Slots appear when a subscriber connects." />} />
      {drop && (
        <TypedConfirm title={`Drop slot ${drop.name}`} expected={drop.name} confirmLabel="Drop slot" onClose={() => setDrop(null)}
          onConfirm={async () => {
            const out = await api<{ dropped: boolean }>(`/api/lakebase/${lb.ref}/replication/slots/${encodeURIComponent(drop.name)}?confirm=${encodeURIComponent(drop.name)}`, { method: "DELETE" });
            toast.success(out.dropped ? `Slot ${drop.name} dropped` : `${drop.name} was already gone`);
            onChanged();
          }}>
          Its reader, if one comes back, cannot continue from where it stopped and has to copy its data again.
        </TypedConfirm>
      )}
    </Panel>
  );
}
