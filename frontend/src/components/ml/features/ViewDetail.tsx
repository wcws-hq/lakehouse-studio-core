// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Clock, Database, Info, KeyRound, Layers, RefreshCw, Search, Table2, Tags, Package } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { Badge, Button, Page, PageHeader, Table, toast, type Column } from "@/components/shell";
import { Card, ConfirmDialog, ErrorBox, KeyValues, TagPill, linkCls, useFeatureStoreBlock, useFetch } from "../ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { ErrText, Loading, ttlLabel, useStore, type Entity, type Frame, type FView } from "./shared";
import { Freshness } from "./Freshness";
import { OnlineLookup } from "./OnlineLookup";
import { useMaterialize } from "./Materialize";

type Detail = FView & { entity_detail: Entity | null; sample: Frame; services: string[] };
type SchemaRow = { name: string; dtype: ReactNode; role: ReactNode };

const SCHEMA_COLUMNS: Column<SchemaRow>[] = [
  { key: "name", header: "Name", cell: (r) => <span className="mono text-[12px]">{r.name}</span> },
  { key: "dtype", header: "Feast dtype", cell: (r) => r.dtype },
  { key: "role", header: "Role", cell: (r) => r.role },
];

export function ViewDetail() {
  const name = decodeURIComponent(useParams<{ name: string }>().name);
  const router = useRouter();
  const blocked = useFeatureStoreBlock(); // deleting and materializing a view run Feast: refused (403) without code.execute and catalog.write, and to a read-only role
  const canChange = blocked === undefined;
  const canEdit = useCanChange(); // sharing a view is an access list change: only a read-only role cannot
  const view = useFetch<Detail>(`/api/features/views/${encodeURIComponent(name)}`);
  const store = useStore();
  const [deleting, setDeleting] = useState(false);
  const [sharing, setSharing] = useState(false);
  const mat = useMaterialize(view.reload);
  const v = view.data && view.data.name === name ? view.data : null;
  const crumbs = [{ label: "Feature Store", href: "/features" }, { label: name }];

  if (!v) {
    return (
      <Page>
        <PageHeader title={name} icon={<Layers />} iconHue="emerald" breadcrumb={crumbs} />
        {view.error ? <><ErrorBox>{view.error}</ErrorBox><div className="mt-3"><Button href="/features">Back to Feature Store</Button></div></> : <Loading />}
      </Page>
    );
  }
  const ent = v.entity_detail;
  const tags = Object.entries(v.tags);
  const schema: SchemaRow[] = [
    { name: v.key_column, dtype: ent?.value_type ?? "-", role: <Badge tone="info" icon={<KeyRound />}>Entity key</Badge> },
    { name: v.timestamp_column ?? "event_timestamp", dtype: "Timestamp", role: <Badge tone="info" icon={<Clock />}>{v.timestamp_column ? "Event time" : "Event time (set at export)"}</Badge> },
    ...v.features.map((f) => ({ name: f.name, dtype: f.dtype, role: <Badge tone="violet">Feature</Badge> })),
  ];
  const sampleColumns: Column<unknown[]>[] = v.sample.columns.map((c, j) => ({
    key: c, header: c, className: "mono", cell: (r) => (r[j] === null ? <span className="text-[var(--muted)]">null</span> : String(r[j])),
  }));

  return (
    <Page>
      <PageHeader title={v.name} icon={<Layers />} iconHue="emerald" breadcrumb={crumbs}
        description={<span className="inline-flex flex-wrap items-center gap-3">{v.online ? <Badge tone="ok" dot>Online</Badge> : <Badge>Offline</Badge>}<span>Entity {v.entity}</span><span className="mono text-[12px]">{v.schema_name}.{v.table_name}</span></span>}
        actions={<>
          <Button disabled={!canEdit} title={canEdit ? undefined : READ_ONLY_REASON} onClick={() => setSharing(true)}>Permissions</Button>
          <Button variant="danger" disabled={!canChange} title={blocked} onClick={() => setDeleting(true)}>Delete</Button>
          <Button variant="primary" icon={<RefreshCw />} disabled={!canChange} title={blocked} onClick={() => mat.start([v.name])} loading={mat.busy}>Materialize</Button>
        </>} />

      <div className="space-y-4">
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          <Card title="Details" icon={<Info />} hue="blue">
            <KeyValues rows={[
              ["Entity", ent ? <>{ent.name} <span className="text-[var(--muted)]">(join key {ent.join_key}, {ent.value_type})</span></> : v.entity],
              ["Source table", `${v.schema_name}.${v.table_name}`],
              ["Engine", v.engine],
              ["Key column", <span key="k" className="mono text-[12px]">{v.key_column}</span>],
              ["Timestamp column", v.timestamp_column ?? <span key="t" className="text-[var(--muted)]">Set at export</span>],
              ["TTL", ttlLabel(v.ttl_days)],
              ["Online", v.online ? "Yes" : "No"],
              ["Created", formatDate(v.created_at)],
              ["Source exported", v.exported_at ? `${formatDate(v.exported_at)} (${v.exported_rows ?? 0} rows)` : "-"],
              ["Last materialized", v.last_materialized_at ? `${formatDate(v.last_materialized_at)} (${timeAgo(v.last_materialized_at)})` : <Badge key="n">Never</Badge>],
              ["Description", v.description ?? "-"],
            ]} />
          </Card>

          <Card title="Schema" icon={<Table2 />} hue="violet" flush><Table columns={SCHEMA_COLUMNS} rows={schema} rowKey={(r) => r.name} /></Card>
        </div>

        <Card title="Freshness" icon={<Clock />} hue="emerald"><Freshness intervals={v.intervals} /></Card>

        <Card title="Data sample" icon={<Database />} hue="cyan" flush right={<span className="text-[12px] text-[var(--muted)]">First 10 exported rows</span>}>
          {v.sample.rows.length === 0 ? <div className="p-4 text-[var(--muted)]">No exported rows.</div> : (
            <Table columns={sampleColumns} rows={v.sample.rows} rowKey={(_, i) => String(i)} />
          )}
        </Card>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <Card title="Tags" icon={<Tags />} hue="amber">
            {tags.length === 0 ? <div className="text-[var(--muted)]">No tags.</div> : <div className="flex flex-wrap gap-1">{tags.map(([k, x]) => <TagPill key={k} k={k} v={x} />)}</div>}
          </Card>
          <Card title="Used by feature services" icon={<Package />} hue="amber">
            {v.services.length === 0 ? <div className="text-[var(--muted)]">No feature service uses this view.</div> : (
              <div className="flex flex-wrap gap-3">
                {v.services.map((s) => <Link key={s} href="/features?tab=services" className={linkCls}>{s}</Link>)}
              </div>
            )}
          </Card>
        </div>

        <section>
          <h2 className="mb-2 flex items-center gap-2 text-[16px] font-semibold"><Search size={16} className="text-[var(--accent-4)]" />Try online lookup</h2>
          {store.error && <ErrText message={store.error} />}
          {store.data && <OnlineLookup store={store.data} initialRefs={v.features.map((f) => `${v.name}:${f.name}`)} />}
        </section>
      </div>

      {mat.dialog}
      {sharing && <ObjectAccessDialog open kind="feature-view" objectId={v.name} title={v.name} onClose={() => setSharing(false)} />}
      {deleting && (
        <ConfirmDialog title="Delete feature view?" confirmLabel="Delete" onCancel={() => setDeleting(false)}
          message={<>This removes <b className="text-[var(--text)]">{v.name}</b>, its exported data and its permissions, then re-applies the repository. This takes a few seconds.</>}
          onConfirm={async () => { await api(`/api/features/views/${encodeURIComponent(v.name)}`, { method: "DELETE" }); toast.success("Feature view deleted"); router.push("/features"); }} />
      )}
    </Page>
  );
}
