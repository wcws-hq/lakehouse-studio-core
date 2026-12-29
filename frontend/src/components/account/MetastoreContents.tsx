// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { RefreshCw } from "lucide-react";
import { fmtTime } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Table, type Column } from "@/components/shell";
import type { MetastoreCatalog, MetastoreDetail, MetastoreGrant } from "./MetastoreApi";

const catalogColumns: Column<MetastoreCatalog>[] = [
  { key: "name", header: "Catalog", width: "22%", cell: (c) => <span className="mono font-medium">{c.name}</span> },
  { key: "schemas", header: "Schemas", cell: (c) => (c.schemas.length ? <span className="mono truncate text-[12px]" title={c.schemas.join(", ")}>{c.schemas.join(", ")}</span> : <span className="text-[var(--muted)]">None</span>) },
  { key: "owner", header: "Owner", width: "20%", cell: (c) => c.owner ?? <span className="text-[var(--muted)]">Not recorded</span> },
  { key: "comment", header: "Comment", width: "22%", cell: (c) => c.comment ?? <span className="text-[var(--muted)]">None</span> },
];

/** The catalogs the running server holds. Tables are browsed in the Catalog explorer of an attached workspace. */
export function MetastoreCatalogs({ metastore: m }: { metastore: MetastoreDetail }) {
  if (m.state !== "running") return <EmptyState art="data" title="The metastore is not running" description="Start the metastore to list its catalogs." />;
  return (
    <div>
      <p className="mb-4 text-[var(--muted)]">Create catalogs, schemas and tables from the Catalog explorer of an attached workspace, with the Unity Catalog engine selected.</p>
      <Table<MetastoreCatalog> className="@container @max-[820px]:[&_:is(th,td,col):nth-child(4)]:hidden" columns={catalogColumns} rows={m.catalogs} rowKey={(c) => c.name}
        empty={<EmptyState art="data" title="This metastore has no catalogs yet" description="Catalogs created from an attached workspace appear here." />} />
    </div>
  );
}

const grantColumns: Column<MetastoreGrant>[] = [
  { key: "fqn", header: "Object", width: "30%", cell: (g) => <span className="mono truncate text-[12px]" title={g.fqn}>{g.fqn}</span> },
  { key: "principal", header: "Principal", width: "22%", cell: (g) => g.principal },
  { key: "privilege", header: "Privilege", width: "18%", cell: (g) => <Badge tone="violet">{g.privilege}</Badge> },
  { key: "by", header: "Granted by", width: "18%", cell: (g) => g.granted_by || <span className="text-[var(--muted)]">Unknown</span> },
  { key: "at", header: "Granted", cell: (g) => <span title={fmtTime(g.granted_at)}>{new Date(g.granted_at).toLocaleDateString()}</span> },
];

/** Grants and owners kept for this metastore. They are edited in Catalog > Permissions of an attached workspace and shared by all of them. */
export function MetastorePermissions({ metastore: m }: { metastore: MetastoreDetail }) {
  const owners = Object.entries(m.owners).sort(([a], [b]) => a.localeCompare(b));
  return (
    <div>
      <p className="mb-4 text-[var(--muted)]">
        Permissions are managed in the Catalog explorer of an attached workspace (Permissions tab of an object) and apply in every attached workspace.
        Workspace admins can use every object. Everyone else needs ownership or a grant such as SELECT.
      </p>
      <h3 className="mb-2 text-[16px] font-semibold tracking-[-0.01em]">Grants</h3>
      <Table<MetastoreGrant> className="@container @max-[820px]:[&_:is(th,td,col):nth-child(n+4)]:hidden" columns={grantColumns} rows={m.grants} rowKey={(g) => `${g.fqn}|${g.principal}|${g.privilege}`}
        empty={<EmptyState compact art="list" title="No grants yet" description="Only workspace admins and owners can use the objects." />} />
      <h3 className="mb-2 mt-8 text-[16px] font-semibold tracking-[-0.01em]">Owners</h3>
      <Table<[string, string]> columns={[
        { key: "fqn", header: "Object", width: "50%", cell: ([fqn]) => <span className="mono text-[12px]">{fqn}</span> },
        { key: "owner", header: "Owner", cell: ([, owner]) => owner },
      ]} rows={owners} rowKey={([fqn]) => fqn} empty={<EmptyState compact art="list" title="No owners recorded yet" description="The creator of an object becomes its owner." />} />
    </div>
  );
}

/** The tail of the server log. */
export function MetastoreLog({ metastore: m, onRefresh }: { metastore: MetastoreDetail; onRefresh: () => void }) {
  return (
    <div>
      <div className="mb-3 flex items-center"><Button icon={<RefreshCw />} onClick={onRefresh}>Refresh</Button></div>
      <pre className="mono max-h-[480px] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-[12px] leading-5">{m.log.length ? m.log.join("\n") : "No log output yet."}</pre>
    </div>
  );
}
