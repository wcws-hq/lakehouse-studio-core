// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ChevronLeft, ChevronRight, RotateCcw } from "lucide-react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { Button, EmptyState, IconButton, Select, Table, toast, type Column } from "@/components/shell";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import FetchNotice from "../FetchNotice";
import { Panel } from "@/components/compute/ui";
import { useInstance } from "../context";
import type { Statement, StatementOrder } from "./types";

const PAGE_SIZE = 25;
const ORDERS: { value: StatementOrder; label: string }[] = [
  { value: "total_time", label: "Total time" },
  { value: "mean_time", label: "Average time" },
  { value: "calls", label: "Most calls" },
  { value: "rows", label: "Most rows" },
];
const fmtMs = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(2)} s` : `${n.toFixed(n >= 100 ? 0 : 2)} ms`);

/** The heaviest statements of the database from pg_stat_statements. */
export default function StatementsPanel({ database }: { database: string }) {
  const lb = useInstance();
  const [order, setOrder] = useState<StatementOrder>("total_time");
  const [offset, setOffset] = useState(0);
  const [resetting, setResetting] = useState(false);
  const top = useFetch<{ total: number; items: Statement[] }>(
    `/api/lakebase/${lb.ref}/extensions/pg_stat_statements/top?database=${encodeURIComponent(database)}&order=${order}&limit=${PAGE_SIZE}&offset=${offset}`);
  const total = top.data?.total ?? 0;

  const columns: Column<Statement>[] = [
    { key: "query", header: "Statement", cell: (s) => <span className="mono block truncate text-[12px]" title={s.query}>{s.query}</span> },
    { key: "calls", header: "Calls", width: "90px", align: "right", cell: (s) => s.calls.toLocaleString() },
    { key: "total", header: "Total", width: "100px", align: "right", cell: (s) => fmtMs(s.total_ms) },
    { key: "mean", header: "Average", width: "100px", align: "right", cell: (s) => fmtMs(s.mean_ms) },
    { key: "rows", header: "Rows", width: "100px", align: "right", cell: (s) => s.rows.toLocaleString() },
    { key: "role", header: "Role", width: "120px", cell: (s) => s.role },
  ];

  return (
    <Panel title="Top queries" description="From pg_stat_statements. Statements are shown in their normalised form, with the values replaced by $1, $2." bodyClassName="p-0"
      actions={<div className="flex items-center gap-2">
        <Select aria-label="Order by" value={order} onChange={(v) => { setOrder(v); setOffset(0); }} options={ORDERS} className="min-w-[150px]" />
        <Button size="sm" icon={<RotateCcw />} onClick={() => setResetting(true)}>Reset</Button>
      </div>}>
      {top.error && <div className="p-4"><FetchNotice error={top.error} stale={false} what="the top queries" onRetry={top.reload} /></div>}
      {!top.error && (
        <Table columns={columns} rows={top.data?.items ?? []} rowKey={(s) => `${s.query_id}-${s.role}`} loading={!top.data} minWidth={760}
          empty={<EmptyState compact art="data" title="No statements recorded yet" description="Run some queries and reload. Statistics start from the last reset or restart." />} />
      )}
      {top.data && total > PAGE_SIZE && (
        <div className="flex items-center justify-end gap-3 border-t border-[var(--divider)] px-4 py-2 text-[12px] text-[var(--muted)]">
          <span className="tnum">{offset + 1} to {Math.min(total, offset + PAGE_SIZE)} of {total}</span>
          <IconButton label="Previous page" icon={<ChevronLeft />} disabled={offset <= 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))} />
          <IconButton label="Next page" icon={<ChevronRight />} disabled={offset + PAGE_SIZE >= total} onClick={() => setOffset(offset + PAGE_SIZE)} />
        </div>
      )}
      {resetting && (
        <ConfirmDialog title="Reset query statistics" confirmLabel="Reset statistics" danger onClose={() => setResetting(false)}
          onConfirm={async () => {
            await api(`/api/lakebase/${lb.ref}/extensions/pg_stat_statements/reset`, { method: "POST", body: JSON.stringify({ database, confirm: true }) });
            toast.success("Query statistics were cleared");
            setOffset(0);
            top.reload();
          }}>
          This clears the collected statistics of every database on this server, not only {database}. Collection continues right away.
        </ConfirmDialog>
      )}
    </Panel>
  );
}
