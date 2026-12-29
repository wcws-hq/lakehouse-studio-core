// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Database, Folder, Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { fmtBytes, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Input, Skeleton, Table, toast, type Column } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { Panel } from "@/components/compute/ui";
import FetchNotice from "./FetchNotice";
import { NEEDS_MANAGE, useInstance } from "./context";
import TypedConfirm from "./TypedConfirm";
import type { DatabaseRow, SchemaRow } from "./types";

const NAME_HINT = "Lower-case letters, digits and underscores, starting with a letter or underscore. 63 characters at most.";
const NAME_PATTERN = /^[a-z_][a-z0-9_]{0,62}$/;
const DEFAULT_SCHEMA = "public"; // PostgreSQL's own default schema: it cannot be dropped

/** Ask for one identifier. The server validates it again; this only saves a round trip. */
function NameDialog({ title, label, action, onSubmit, onClose }: { title: string; label: string; action: string; onSubmit: (name: string) => Promise<void>; onClose: () => void }) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const valid = NAME_PATTERN.test(name);
  const submit = async () => {
    if (inflight.current || !valid) return;
    inflight.current = true;
    setBusy(true);
    try {
      await onSubmit(name);
      onClose();
    } catch (e) {
      toast.error(e);
      inflight.current = false;
      setBusy(false);
    }
  };
  return (
    <Dialog title={title} onClose={onClose} footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={submit}>{action}</Button></>}>
      <Field label={label} hint={NAME_HINT} error={name && !valid ? "That name is not allowed." : undefined}>
        <Input value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" spellCheck={false} onKeyDown={(e) => { if (e.key === "Enter") void submit(); }} />
      </Field>
    </Dialog>
  );
}

export default function DatabasesTab() {
  const lb = useInstance();
  const dbs = useFetch<{ databases: DatabaseRow[] }>(`/api/lakebase/${lb.ref}/databases`, 10000);
  const [selected, setSelected] = useState<string | null>(null);
  // A database dropped elsewhere, or one left selected from another instance, falls back to the first one listed.
  const names = dbs.data?.databases.map((d) => d.name) ?? [];
  const open = selected && names.includes(selected) ? selected : names[0] ?? null;
  const schemas = useFetch<{ database: string; schemas: SchemaRow[] }>(open ? `/api/lakebase/${lb.ref}/databases/${encodeURIComponent(open)}/schemas` : null, 10000);
  const shownSchemas = schemas.data?.database === open ? schemas.data.schemas : null; // the answer on screen may belong to the database picked before
  const [dialog, setDialog] = useState<{ kind: "database" } | { kind: "schema" } | { kind: "drop-database"; name: string } | { kind: "drop-schema"; name: string } | null>(null);

  const dbColumns: Column<DatabaseRow>[] = [
    { key: "name", header: "Name", cell: (r) => <span className="flex items-center gap-2"><Database size={14} className="shrink-0 text-[var(--accent-4)]" aria-hidden />{r.name}</span> },
    { key: "owner", header: "Owner", width: "140px", cell: (r) => r.owner },
    { key: "size", header: "Size", width: "110px", align: "right", cell: (r) => fmtBytes(r.size_bytes) },
    { key: "conns", header: "Connections", width: "110px", align: "right", cell: (r) => r.connections },
    { key: "act", header: "", width: "48px", align: "right", cell: (r) => <IconButton label={`Drop ${r.name}`} icon={<Trash2 />} size="sm" disabled={!lb.canManage} onClick={() => setDialog({ kind: "drop-database", name: r.name })} /> },
  ];
  const schemaColumns: Column<SchemaRow>[] = [
    { key: "name", header: "Schema", cell: (r) => <span className="flex items-center gap-2"><Folder size={14} className="shrink-0 text-[var(--accent-3)]" aria-hidden />{r.name}{r.name === DEFAULT_SCHEMA && <Badge tone="neutral">Default</Badge>}</span> },
    { key: "owner", header: "Owner", width: "140px", cell: (r) => r.owner },
    { key: "tables", header: "Tables", width: "90px", align: "right", cell: (r) => r.tables },
    { key: "size", header: "Size", width: "110px", align: "right", cell: (r) => fmtBytes(r.size_bytes) },
    { key: "act", header: "", width: "48px", align: "right", cell: (r) => r.name === DEFAULT_SCHEMA ? null : <IconButton label={`Drop ${r.name}`} icon={<Trash2 />} size="sm" disabled={!lb.canManage} onClick={() => setDialog({ kind: "drop-schema", name: r.name })} /> },
  ];

  if (!dbs.data) {
    return dbs.error
      ? <FetchNotice error={dbs.error} stale={false} what="the databases" onRetry={dbs.reload} />
      : <div role="status" aria-label="Loading" className="flex flex-col gap-4"><Skeleton className="h-40 w-full" /><Skeleton className="h-40 w-full" /></div>;
  }
  const stopped = lb.instance != null && lb.instance.status !== "ready";
  return (
    <div className="flex flex-col gap-4">
      <FetchNotice error={dbs.error} stale what="the databases" onRetry={dbs.reload} />
      {stopped && <Notice tone="warn">The instance is not running, so the figures below may be out of date. Start it on the Overview tab.</Notice>}
      <Panel title="Databases" bodyClassName="p-0" actions={<Button icon={<Plus />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog({ kind: "database" })}>New database</Button>}>
        <Table columns={dbColumns} rows={dbs.data.databases} rowKey={(r) => r.name} onRowClick={(r) => setSelected(r.name)}
          empty={<EmptyState compact art="data" title="No databases" description="Create one to start." />} />
      </Panel>
      <Panel title={open ? `Schemas in ${open}` : "Schemas"} description="Pick a database above to see its schemas." bodyClassName="p-0"
        actions={open ? <Button icon={<Plus />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog({ kind: "schema" })}>New schema</Button> : undefined}>
        {schemas.error && <div className="p-4"><FetchNotice error={schemas.error} stale={shownSchemas != null} what={`the schemas of ${open}`} onRetry={schemas.reload} /></div>}
        {!(schemas.error && !shownSchemas) && (
          <Table columns={schemaColumns} rows={shownSchemas ?? []} rowKey={(r) => r.name}
            empty={<EmptyState compact art="data" title={shownSchemas ? "No schemas" : "Loading"} />} />
        )}
      </Panel>
      {dialog?.kind === "database" && (
        <NameDialog title="New database" label="Database name" action="Create" onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            const out = await api<{ created: boolean }>(`/api/lakebase/${lb.ref}/databases`, { method: "POST", body: JSON.stringify({ name }) });
            if (out.created) toast.success("Database created"); else toast.info(`A database named ${name} already exists. Nothing was changed.`);
            dbs.reload();
          }} />
      )}
      {dialog?.kind === "schema" && open && (
        <NameDialog title={`New schema in ${open}`} label="Schema name" action="Create" onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            const out = await api<{ created: boolean }>(`/api/lakebase/${lb.ref}/databases/${encodeURIComponent(open)}/schemas`, { method: "POST", body: JSON.stringify({ name }) });
            if (out.created) toast.success("Schema created"); else toast.info(`A schema named ${name} already exists in ${open}. Nothing was changed.`);
            schemas.reload();
          }} />
      )}
      {dialog?.kind === "drop-database" && (
        <TypedConfirm title="Drop database" expected={dialog.name} confirmLabel="Drop database" onClose={() => setDialog(null)}
          onConfirm={async () => {
            const out = await api<{ dropped: boolean }>(`/api/lakebase/${lb.ref}/databases/${encodeURIComponent(dialog.name)}?confirm=${encodeURIComponent(dialog.name)}`, { method: "DELETE" });
            if (out.dropped) toast.success("Database dropped"); else toast.info(`${dialog.name} does not exist any more. Nothing was changed.`);
            setSelected(null);
            dbs.reload();
          }}>
          This deletes the database and everything in it for good. Anyone connected to it is disconnected.
        </TypedConfirm>
      )}
      {dialog?.kind === "drop-schema" && open && (
        <TypedConfirm title="Drop schema" expected={dialog.name} confirmLabel="Drop schema" onClose={() => setDialog(null)}
          onConfirm={async () => {
            const out = await api<{ dropped: boolean }>(`/api/lakebase/${lb.ref}/databases/${encodeURIComponent(open)}/schemas/${encodeURIComponent(dialog.name)}?confirm=${encodeURIComponent(dialog.name)}`, { method: "DELETE" });
            if (out.dropped) toast.success("Schema dropped"); else toast.info(`${dialog.name} does not exist any more. Nothing was changed.`);
            schemas.reload();
          }}>
          A schema that still holds tables, views or functions is not dropped. Drop those first.
        </TypedConfirm>
      )}
    </div>
  );
}
