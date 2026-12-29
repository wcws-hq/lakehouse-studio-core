// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, Eye, Shield, SquareFunction, Table2, TriangleAlert } from "lucide-react";
import { api, ApiError } from "@/app/lib";
import { Toggle, useFetch } from "@/components/admin/ui";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import Notice from "@/components/compute/Notice";
import FetchNotice from "../FetchNotice";
import { Panel } from "@/components/compute/ui";
import { Badge, Button, EmptyState, IconButton, SearchInput, Select, Table, toast, type Column } from "@/components/shell";
import AccessDialog from "./AccessDialog";
import RlsEditor from "./RlsEditor";
import { FUNCTION_PRIVILEGES, TABLE_PRIVILEGES, type ApiObject, type DataApiStatus, type GrantRole, type ObjectKind, type ObjectsPage } from "./types";

const PRIVILEGE_ORDER: readonly string[] = [...TABLE_PRIVILEGES, ...FUNCTION_PRIVILEGES];
const PAGE_SIZE = 25;
const SEARCH_DELAY_MS = 300;
const KIND_OPTIONS = [
  { value: "", label: "Tables, views and functions" },
  { value: "table", label: "Tables" },
  { value: "view", label: "Views" },
  { value: "function", label: "Functions" },
];
const KIND_ICON: Record<ObjectKind, ReactNode> = { table: <Table2 />, view: <Eye />, function: <SquareFunction /> };

const keyOf = (o: ApiObject) => `${o.kind}:${o.name}(${o.signature})`;

/** The tables, views and functions of an exposed schema with an on/off switch each, who may do what, and whether row-level security protects them. */
export default function ObjectsPanel({ lbRef, status, roles, onExample, onChanged }:
  { lbRef: string; status: DataApiStatus; roles: GrantRole[]; onExample: (name: string | null) => void; onChanged: () => void }) {
  const exposed = status.settings.exposed_schemas;
  const [schema, setSchema] = useState<string | null>(null);
  const active = schema && exposed.includes(schema) ? schema : exposed[0] ?? null;
  const [kind, setKind] = useState("");
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [dialog, setDialog] = useState<{ type: "access" | "rls" | "public-off"; object: ApiObject } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const inflight = useRef(false);

  useEffect(() => {
    const t = setTimeout(() => { setQ(search); setOffset(0); }, SEARCH_DELAY_MS);
    return () => clearTimeout(t);
  }, [search]);

  const query = new URLSearchParams({ schema: active ?? "", limit: String(PAGE_SIZE), offset: String(offset) });
  if (kind) query.set("kind", kind);
  if (q) query.set("q", q);
  const page = useFetch<ObjectsPage>(active ? `/api/lakebase/${lbRef}/data-api/objects?${query}` : null);
  const items = page.data?.items;
  useEffect(() => {
    onExample(items?.find((o) => o.kind !== "function" && o.granted)?.name ?? null);
  }, [items, onExample]);

  const roleName = (pg: string) => roles.find((r) => r.pg_role === pg)?.name ?? pg;
  const changed = () => { page.reload(); onChanged(); };

  const turnOff = async (o: ApiObject, revokePublic: boolean) => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(keyOf(o));
    try {
      await api(`/api/lakebase/${lbRef}/data-api/objects`, {
        method: "PUT", quiet: true,
        body: JSON.stringify({ schema: o.schema, name: o.name, kind: o.kind, signature: o.signature, enabled: false, grants: [], revoke_public: revokePublic }),
      });
      toast.success(`${o.name} is no longer available through the Data API`);
      changed();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && o.public.length > 0) setDialog({ type: "public-off", object: o });
      else toast.error(e);
    } finally {
      inflight.current = false;
      setBusy(null);
    }
  };

  const columns: Column<ApiObject>[] = [
    { key: "name", header: "Name", width: "26%", cell: (o) => (
      <span className="flex min-w-0 items-center gap-2">
        <span className="shrink-0 text-[var(--muted)] [&_svg]:size-4" aria-hidden>{KIND_ICON[o.kind]}</span>
        <span className="mono truncate" title={o.kind === "function" ? `${o.name}(${o.signature})` : o.name}>{o.name}{o.kind === "function" ? `(${o.signature})` : ""}</span>
        {o.warnings.length > 0 && <span title={o.warnings.join(" ")} className="shrink-0 text-[var(--warn)]"><TriangleAlert size={14} role="img" aria-label="Warning" /></span>}
      </span>) },
    { key: "on", header: "Available", width: "110px", cell: (o) => (
      <span className="flex items-center gap-2">
        <Toggle checked={o.granted} label={`${o.name} available through the Data API`} disabled={busy === keyOf(o)}
          onChange={(on) => { if (on) setDialog({ type: "access", object: o }); else void turnOff(o, false); }} />
      </span>) },
    { key: "access", header: "Who can do what", cell: (o) => {
      const rows = Object.entries(o.grants);
      if (!o.granted) return <span className="text-[var(--muted)]">Nobody</span>;
      return (
        <span className="flex flex-wrap gap-1">
          {rows.map(([pg, p]) => <Badge key={pg} tone="neutral">{roleName(pg)}: {[...p].sort((a, b) => PRIVILEGE_ORDER.indexOf(a) - PRIVILEGE_ORDER.indexOf(b)).map((x) => x.toLowerCase()).join(", ")}</Badge>)}
          {o.public.length > 0 && <Badge tone="warn">Every role (PostgreSQL default)</Badge>}
          {!o.schema_exposed && <Badge tone="warn">Schema not exposed</Badge>}
          {o.drift && <Badge tone="warn">Changed outside this page</Badge>}
        </span>);
    } },
    { key: "rls", header: "Row security", width: "160px", cell: (o) => {
      if (o.kind === "function") return <span className="text-[var(--muted)]">Not applicable</span>;
      if (o.kind === "view") return <span className="text-[var(--muted)]">Follows the tables</span>;
      return o.rls ? <Badge tone="ok" dot>On, {o.policies} {o.policies === 1 ? "policy" : "policies"}</Badge> : <Badge tone={o.granted ? "warn" : "neutral"} dot>Off</Badge>;
    } },
    { key: "act", header: "", width: "120px", align: "right", cell: (o) => (
      <span className="flex justify-end gap-1">
        {o.granted && <Button size="sm" onClick={() => setDialog({ type: "access", object: o })}>Access</Button>}
        {o.kind === "table" && <IconButton label={`Row-level security of ${o.name}`} icon={<Shield />} size="sm" onClick={() => setDialog({ type: "rls", object: o })} />}
      </span>) },
  ];

  return (
    <Panel title="Tables, views and functions" description="Nothing is reachable until you turn it on here. PostgreSQL enforces every choice, whatever the caller sends."
      bodyClassName="p-0"
      actions={exposed.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2">
          {exposed.length > 1 && <Select aria-label="Schema" value={active} onChange={(v) => { setSchema(v); setOffset(0); }} options={exposed.map((s) => ({ value: s, label: s }))} className="min-w-[140px]" />}
          <Select aria-label="Kind" value={kind} onChange={(v) => { setKind(v); setOffset(0); }} options={KIND_OPTIONS} className="min-w-[200px]" />
          <SearchInput value={search} onValueChange={setSearch} placeholder="Find by name" aria-label="Find by name" wrapperClassName="w-[200px]" />
        </div>
      ) : undefined}>
      {exposed.length === 0 ? (
        <div className="p-4"><EmptyState compact art="data" title="No schema is exposed" description="Choose at least one schema in the settings above. Its tables then appear here." /></div>
      ) : page.error ? <div className="p-4"><FetchNotice error={page.error} stale={false} what="the tables" onRetry={page.reload} /></div> : (
        <>
          {page.data && page.data.items.some((o) => o.kind === "table" && o.granted && !o.rls) && (
            <div className="p-4 pb-0"><Notice tone="warn">Some tables that are turned on have row-level security off: every role with access sees every row. Use the shield button to add policies.</Notice></div>
          )}
          <Table columns={columns} rows={items ?? []} rowKey={keyOf} loading={!page.data} minWidth={780}
            empty={<EmptyState compact art="data" title={q || kind ? "Nothing matches" : "This schema is empty"} description={q || kind ? "Try another name or kind." : "Create a table in it, then come back."} />} />
          {page.data && page.data.total > PAGE_SIZE && (
            <div className="flex items-center justify-end gap-3 border-t border-[var(--divider)] px-4 py-2 text-[12px] text-[var(--muted)]">
              <span className="tnum">{offset + 1} to {Math.min(page.data.total, offset + PAGE_SIZE)} of {page.data.total}</span>
              <IconButton label="Previous page" icon={<ChevronLeft />} disabled={offset <= 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))} />
              <IconButton label="Next page" icon={<ChevronRight />} disabled={offset + PAGE_SIZE >= page.data.total} onClick={() => setOffset(offset + PAGE_SIZE)} />
            </div>
          )}
        </>
      )}
      {dialog?.type === "access" && <AccessDialog lbRef={lbRef} object={dialog.object} roles={roles} onClose={() => setDialog(null)} onSaved={changed} />}
      {dialog?.type === "rls" && <RlsEditor lbRef={lbRef} schema={dialog.object.schema} table={dialog.object.name} onClose={() => setDialog(null)} onChanged={changed} />}
      {dialog?.type === "public-off" && (
        <ConfirmDialog title={`Turn off ${dialog.object.name}`} confirmLabel="Turn off and revoke from everyone" danger onClose={() => setDialog(null)}
          onConfirm={async () => {
            const o = dialog.object;
            await api(`/api/lakebase/${lbRef}/data-api/objects`, {
              method: "PUT", body: JSON.stringify({ schema: o.schema, name: o.name, kind: o.kind, signature: o.signature, enabled: false, grants: [], revoke_public: true }),
            });
            toast.success(`${o.name} is no longer available through the Data API`);
            changed();
          }}>
          PostgreSQL gives {dialog.object.name} to every database role by default, so the Data API roles keep it after this unless that default is removed too.
          Removing it also stops other database users from using it unless you grant it to them again.
        </ConfirmDialog>
      )}
    </Panel>
  );
}
