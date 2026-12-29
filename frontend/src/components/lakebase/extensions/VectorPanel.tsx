// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { fmtBytes, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Table, toast, type Column } from "@/components/shell";
import FetchNotice from "../FetchNotice";
import { Panel } from "@/components/compute/ui";
import { useInstance } from "../context";
import TypedConfirm from "../TypedConfirm";
import type { VectorColumn, VectorColumns, VectorIndex } from "./types";
import VectorIndexWizard from "./VectorIndexWizard";

const PAGE = 100;

/** pgvector: the embedding columns of the database, the HNSW and IVFFlat indexes on them, and the wizard that builds a new one. */
export default function VectorPanel({ database }: { database: string }) {
  const lb = useInstance();
  const qs = `database=${encodeURIComponent(database)}&limit=${PAGE}`;
  const cols = useFetch<VectorColumns>(`/api/lakebase/${lb.ref}/extensions/vector/columns?${qs}`);
  const idx = useFetch<{ total: number; indexes: VectorIndex[] }>(`/api/lakebase/${lb.ref}/extensions/vector/indexes?${qs}`);
  const [wizard, setWizard] = useState<{ start: VectorColumn | null } | null>(null);
  const [drop, setDrop] = useState<VectorIndex | null>(null);

  const reload = () => { cols.reload(); idx.reload(); };
  const columnRows: Column<VectorColumn>[] = [
    { key: "col", header: "Column", cell: (c) => <span className="mono">{c.schema}.{c.table}.{c.column}</span> },
    { key: "type", header: "Type", width: "130px", cell: (c) => c.dimensions === null ? <Badge tone="warn">{c.type}, no size</Badge> : `${c.type}(${c.dimensions})` },
    { key: "rows", header: "Rows", width: "110px", align: "right", cell: (c) => c.estimated_rows === null ? <span className="text-[var(--muted)]">Not counted yet</span> : `about ${c.estimated_rows.toLocaleString()}` },
    { key: "idx", header: "Indexes", width: "90px", align: "right", cell: (c) => c.vector_indexes },
    { key: "act", header: "", width: "130px", align: "right", cell: (c) => <Button size="sm" disabled={c.dimensions === null} onClick={() => setWizard({ start: c })}>Create index</Button> },
  ];
  const indexRows: Column<VectorIndex>[] = [
    { key: "name", header: "Index", cell: (i) => <span className="mono" title={i.definition}>{i.name}</span> },
    { key: "on", header: "On", cell: (i) => <span className="mono">{i.table}{i.column ? `.${i.column}` : ""}</span> },
    { key: "method", header: "Method", width: "90px", cell: (i) => i.method.toUpperCase() },
    { key: "ops", header: "Operator class", width: "170px", cell: (i) => <span className="mono text-[12px]">{i.opclass}</span> },
    { key: "opt", header: "Settings", width: "170px", cell: (i) => i.options.join(", ") || "defaults" },
    { key: "size", header: "Size", width: "90px", align: "right", cell: (i) => fmtBytes(i.size_bytes) },
    { key: "valid", header: "State", width: "100px", cell: (i) => i.valid ? <Badge tone="ok" dot>Valid</Badge> : <Badge tone="err" dot>Invalid</Badge> },
    { key: "drop", header: "", width: "48px", align: "right", cell: (i) => <IconButton label={`Drop ${i.name}`} icon={<Trash2 />} size="sm" onClick={() => setDrop(i)} /> },
  ];

  return (
    <Panel title="Vector indexes" description={cols.data?.version ? `pgvector ${cols.data.version}. Indexes make nearest-neighbour searches fast on large tables.` : "pgvector"} bodyClassName="p-0"
      actions={<Button icon={<Plus />} disabled={!cols.data || cols.data.columns.every((c) => c.dimensions === null)} onClick={() => setWizard({ start: null })}>New index</Button>}>
      {(cols.error || idx.error) && <div className="p-4"><FetchNotice error={cols.error ?? idx.error} stale={cols.data != null && idx.data != null} what="the vector columns and indexes" onRetry={reload} /></div>}
      <Table columns={columnRows} rows={cols.data?.columns ?? []} rowKey={(c) => `${c.schema}.${c.table}.${c.column}`} loading={!cols.data && !cols.error} minWidth={620}
        empty={<EmptyState compact art="data" title="No vector columns in this database" description="Add a column of type vector(N) to a table and it shows up here." />} />
      <div className="border-t border-[var(--divider)] px-4 py-2 text-[12px] font-semibold tracking-wide text-[var(--muted)]">Existing indexes</div>
      <Table columns={indexRows} rows={idx.data?.indexes ?? []} rowKey={(i) => `${i.schema}.${i.name}`} loading={!idx.data && !idx.error} minWidth={900}
        empty={<EmptyState compact art="data" title="No vector indexes yet" description="Without one, every search compares the query to every row. That is exact, and fine for small tables." />} />
      {((cols.data?.total ?? 0) > PAGE || (idx.data?.total ?? 0) > PAGE) && <p className="border-t border-[var(--divider)] px-4 py-2 text-[12px] text-[var(--muted)]">Showing the first {PAGE} columns and indexes. Use psql for the rest.</p>}
      {wizard && cols.data && <VectorIndexWizard columns={cols.data.columns} options={cols.data.options} start={wizard.start} database={database} onDone={reload} onClose={() => setWizard(null)} />}
      {drop && (
        <TypedConfirm title={`Drop ${drop.name}`} expected={drop.name} confirmLabel="Drop index" onClose={() => setDrop(null)}
          onConfirm={async (typed) => {
            await api(`/api/lakebase/${lb.ref}/extensions/vector/indexes/${encodeURIComponent(drop.schema)}/${encodeURIComponent(drop.name)}?confirm=${encodeURIComponent(typed)}&database=${encodeURIComponent(database)}`, { method: "DELETE" });
            toast.success(`Dropped ${drop.name}`);
            reload();
          }}>
          Searches on {drop.table}{drop.column ? `.${drop.column}` : ""} fall back to scanning every row until you build another index. The table data is not touched.
        </TypedConfirm>
      )}
    </Panel>
  );
}
