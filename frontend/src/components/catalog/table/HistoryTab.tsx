// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Badge, Chip, EmptyState, Select, Table, type Column } from "@/components/shell";
import { cat, enc, fmtStamp, type Overview } from "../api";
import DeltaHistory from "../delta/DeltaHistory";
import { TableCard } from "../kit";
import { ErrorBox, Loading, useAsync } from "../ui";

type Event = { ts: string; operation: string; actor: string; detail: string; status: string };
const ALL = "__all";

function statusBadge(status: string) {
  if (!status) return <span className="text-[var(--muted)]">-</span>;
  const tone = status === "success" || status === "pass" ? "ok" : status === "warn" ? "warn" : status === "error" || status === "fail" ? "err" : "neutral";
  const label = tone === "ok" ? "Succeeded" : status === "fail" ? "Failed" : status === "error" ? "Error" : status === "warn" ? "Warning" : status;
  return <Badge tone={tone}>{label}</Badge>;
}

function EventsTable({ ov }: { ov: Overview }) {
  const q = useAsync(() => cat<Event[]>(`/table/${enc(ov.catalog)}/${enc(ov.schema)}/${enc(ov.name)}/history`), ov.fqn);
  const [user, setUser] = useState(ALL);
  const [op, setOp] = useState(ALL);
  const data = q.data;
  const users = useMemo(() => [...new Set((data ?? []).map((e) => e.actor))].sort(), [data]);
  const ops = useMemo(() => [...new Set((data ?? []).map((e) => e.operation))].sort(), [data]);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!data) return <Loading />;
  const rows = data.filter((e) => (user === ALL || e.actor === user) && (op === ALL || e.operation === op));

  const columns: Column<Event>[] = [
    { key: "ts", header: "Timestamp", width: "20%", cell: (e) => fmtStamp(e.ts) },
    { key: "op", header: "Operation", width: "20%", cell: (e) => e.operation },
    { key: "user", header: "Username", width: "16%", cell: (e) => e.actor },
    { key: "status", header: "Status", width: "12%", cell: (e) => statusBadge(e.status) },
    { key: "detail", header: "Details", cell: (e) => <span className="text-[var(--muted)]" title={e.detail}>{e.detail}</span> },
  ];
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Select value={user} onChange={setUser} aria-label="Users" className="w-[200px]" options={[{ value: ALL, label: "All users" }, ...users.map((u) => ({ value: u, label: u }))]} />
        <Select value={op} onChange={setOp} aria-label="Operations" className="w-[200px]" options={[{ value: ALL, label: "All operations" }, ...ops.map((o) => ({ value: o, label: o }))]} />
      </div>
      <TableCard><Table columns={columns} rows={rows} rowKey={(e, i) => `${e.ts}-${i}`}
        empty={<EmptyState art="list" title={data.length === 0 ? "No history available" : "No events match the filters"}
          description={data.length === 0 ? "Operations recorded for this object, such as dbt runs and DDL issued from this workspace, appear here." : undefined} />} /></TableCard>
    </div>
  );
}

/** Delta tables show their transaction log first; the workspace events (DDL, dbt runs) stay one click away. */
export default function HistoryTab({ ov, onChanged }: { ov: Overview; onChanged: () => void }) {
  const [view, setView] = useState<"versions" | "events">("versions");
  if (!ov.delta) return <EventsTable ov={ov} />;
  return (
    <div>
      <div role="group" aria-label="View" className="mb-3 flex gap-2">
        <Chip selected={view === "versions"} onClick={() => setView("versions")}>Table versions</Chip>
        <Chip selected={view === "events"} onClick={() => setView("events")}>Workspace events</Chip>
      </div>
      {view === "versions" ? <DeltaHistory ov={ov} onChanged={onChanged} /> : <EventsTable ov={ov} />}
    </div>
  );
}
