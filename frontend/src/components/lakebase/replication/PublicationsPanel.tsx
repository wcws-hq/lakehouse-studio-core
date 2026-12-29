// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, Table, toast, type Column } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { Panel } from "@/components/compute/ui";
import { NEEDS_MANAGE, useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import TypedConfirm from "../TypedConfirm";
import PublicationDialog from "./PublicationDialog";
import type { Publication, PublicationList, ReplicationStatus } from "./types";

const OPERATIONS = ["insert", "update", "delete", "truncate"] as const;

/** What a publication covers: its schemas, all tables, or a sample of its tables with the count. */
function scope(p: Publication) {
  if (p.all_tables) return <span>All tables</span>;
  if (p.schemas.length > 0) return <span>Every table of <span className="mono">{p.schemas.join(", ")}</span> ({p.table_count})</span>;
  return <span title={p.sample.join(", ")}>{p.table_count} {p.table_count === 1 ? "table" : "tables"}: <span className="mono text-[12px]">{p.sample.slice(0, 3).join(", ")}{p.table_count > 3 ? ", ..." : ""}</span></span>;
}

/** Publications of one database. They are created by the administrator role here: the SQL role is refused CREATE, ALTER and DROP PUBLICATION. */
export default function PublicationsPanel({ database, status, list, error, onRetry, onChanged }:
  { database: string; status: ReplicationStatus | null; list: PublicationList | null; error: string | null; onRetry: () => void; onChanged: () => void }) {
  const lb = useInstance();
  const [dialog, setDialog] = useState<"create" | Publication | null>(null);
  const columns: Column<Publication>[] = [
    { key: "name", header: "Publication", width: "20%", cell: (p) => <span className="mono font-medium">{p.name}</span> },
    { key: "scope", header: "Covers", cell: scope },
    { key: "ops", header: "Sends", width: "22%", cell: (p) => <span className="flex flex-wrap gap-1">{OPERATIONS.filter((o) => p[o]).map((o) => <Badge key={o} tone="neutral">{o}</Badge>)}</span> },
    { key: "owner", header: "Owner", width: "12%", cell: (p) => <span className="mono text-[12px]">{p.owner}</span> },
    { key: "act", header: "", width: "100px", align: "right", cell: (p) => <Button size="sm" variant="danger" icon={<Trash2 />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog(p)}>Drop</Button> },
  ];
  return (
    <Panel title="Publications" description={`Which changes of ${database} subscribers can receive.`} bodyClassName="p-0"
      actions={<Button icon={<Plus />} disabled={!lb.canManage || !status?.available} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog("create")}>New publication</Button>}>
      {status?.available && !status.ready_to_publish && (
        <div className="p-4 pb-0"><Notice tone="info">A publication can be made now, but nothing streams until the server runs with wal_level logical. Turn on publishing above and restart.</Notice></div>
      )}
      {error && <div className="p-4"><FetchNotice error={error} stale={list != null} what="the publications" onRetry={onRetry} /></div>}
      <Table columns={columns} rows={list?.items ?? []} rowKey={(p) => p.name} loading={!list && !error} minWidth={760}
        empty={<EmptyState compact art="list" title="No publications" description="Create one to let another PostgreSQL server follow the tables you choose." />} />
      {list?.truncated && <div className="px-4 pb-3"><Notice tone="info">Only the first publications are listed.</Notice></div>}
      {dialog === "create" && <PublicationDialog database={database} schemaPublications={status?.schema_publications ?? false} onDone={onChanged} onClose={() => setDialog(null)} />}
      {dialog && dialog !== "create" && (
        <TypedConfirm title={`Drop ${dialog.name}`} expected={dialog.name} confirmLabel="Drop publication" onClose={() => setDialog(null)}
          onConfirm={async () => {
            const out = await api<{ dropped: boolean }>(`/api/lakebase/${lb.ref}/replication/publications/${encodeURIComponent(dialog.name)}?confirm=${encodeURIComponent(dialog.name)}&database=${encodeURIComponent(database)}`, { method: "DELETE" });
            toast.success(out.dropped ? `Publication ${dialog.name} dropped` : `${dialog.name} was already gone`);
            onChanged();
          }}>
          Subscribers that still use {dialog.name} report an error until they are refreshed or dropped. The tables and their rows are not touched.
        </TypedConfirm>
      )}
    </Panel>
  );
}
