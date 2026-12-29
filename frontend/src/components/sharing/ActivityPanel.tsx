// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { ChevronLeft, ChevronRight, RefreshCw } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, Input, Select, Table, type Column } from "@/components/shell";
import { fmtBytes, fmtStamp } from "@/components/catalog/api";
import { ErrorBox, Loading, useAsync } from "@/components/catalog/ui";
import { OPERATIONS, sharing, type ActivityRow, type Recipient, type Share } from "./api";

const PAGE = 50;
const ANY = "";
const OUTCOMES = [{ value: ANY, label: "Any outcome" }, { value: "ok", label: "Succeeded" }, { value: "denied", label: "Denied" }, { value: "error", label: "Failed" }];

export default function ActivityPanel() {
  const [recipient, setRecipient] = useState(useSearchParams().get("recipient") ?? ANY);
  const [share, setShare] = useState(ANY);
  const [operation, setOperation] = useState(ANY);
  const [outcome, setOutcome] = useState(ANY);
  const [table, setTable] = useState("");
  const [page, setPage] = useState(0);

  const recipients = useAsync(() => sharing<Recipient[]>("/recipients"), "sharing-recipients");
  const shares = useAsync(() => sharing<Share[]>("/shares"), "sharing-shares");
  const params = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) });
  for (const [k, v] of Object.entries({ recipient, share, operation, outcome, table: table.trim() })) if (v) params.set(k, v);
  const q = useAsync(() => sharing<{ total: number; items: ActivityRow[] }>(`/activity?${params}`), `sharing-activity:${params}`);

  const filter = <T,>(set: (v: T) => void) => (v: T) => { set(v); setPage(0); };
  const columns: Column<ActivityRow>[] = [
    { key: "ts", header: "Time", width: "18%", cell: (a) => <span title={a.ts}>{fmtStamp(a.ts)}</span> },
    { key: "who", header: "Recipient", width: "10%", cell: (a) => a.recipient },
    { key: "op", header: "Operation", width: "19%", cell: (a) => <span className="flex items-center gap-1.5 whitespace-nowrap">{OPERATIONS.find((o) => o.value === a.operation)?.label ?? a.operation}{a.note && <Badge>{a.note}</Badge>}</span> },
    { key: "target", header: "Share and table", cell: (a) => <span className="truncate">{[a.share, a.schema_name, a.table_name].filter(Boolean).join(".")}</span> },
    { key: "status", header: "Status", width: "8%", cell: (a) => <Badge tone={a.status < 400 ? "ok" : a.status === 401 || a.status === 403 ? "warn" : "err"} dot>{a.status}</Badge> },
    { key: "rows", header: "Rows", width: "6%", align: "right", cell: (a) => a.rows || "" },
    { key: "files", header: "Files", width: "6%", align: "right", cell: (a) => a.files || "" },
    { key: "bytes", header: "Bytes", width: "8%", align: "right", cell: (a) => a.bytes ? fmtBytes(a.bytes) : "" },
    { key: "ip", header: "Address", width: "10%", cell: (a) => a.ip ?? "" },
  ];
  const total = q.data?.total ?? 0;
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Select aria-label="Recipient" value={recipient} onChange={filter(setRecipient)} className="w-[170px]"
          options={[{ value: ANY, label: "Any recipient" }, ...(recipients.data ?? []).map((r) => ({ value: r.name, label: r.name })), ...(recipient && !(recipients.data ?? []).some((r) => r.name === recipient) ? [{ value: recipient, label: recipient }] : [])]} />
        <Select aria-label="Share" value={share} onChange={filter(setShare)} className="w-[150px]" options={[{ value: ANY, label: "Any share" }, ...(shares.data ?? []).map((s) => ({ value: s.name, label: s.name }))]} />
        <Select aria-label="Operation" value={operation} onChange={filter(setOperation)} className="w-[170px]" options={[{ value: ANY, label: "Any operation" }, ...OPERATIONS]} />
        <Select aria-label="Outcome" value={outcome} onChange={filter(setOutcome)} className="w-[150px]" options={OUTCOMES} />
        <Input aria-label="Table" placeholder="Table name" value={table} onChange={(e) => filter(setTable)(e.target.value)} wrapperClassName="w-[160px]" />
        <Button className="ml-auto" icon={<RefreshCw />} onClick={q.reload}>Refresh</Button>
      </div>
      {q.error ? <ErrorBox message={q.error} /> : !q.data ? <Loading /> : (
        <>
          <Table columns={columns} rows={q.data.items} rowKey={(a) => String(a.id)} density="dense"
            empty={<EmptyState compact title={total === 0 && !recipient && !share && !operation && !outcome && !table ? "No requests yet" : "No requests match these filters"}
              description="Every request a recipient makes, including refused ones, is recorded here. File downloads are recorded only when refused." />} />
          <div className="flex items-center justify-end gap-2 py-3 text-[var(--muted)]">
            <span>{total === 0 ? "0 requests" : `${page * PAGE + 1} to ${Math.min(total, (page + 1) * PAGE)} of ${total}`}</span>
            <IconButton label="Previous page" icon={<ChevronLeft />} disabled={page === 0} onClick={() => setPage(page - 1)} />
            <IconButton label="Next page" icon={<ChevronRight />} disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)} />
          </div>
        </>
      )}
    </div>
  );
}
