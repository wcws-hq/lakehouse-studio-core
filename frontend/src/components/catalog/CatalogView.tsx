// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { Plus } from "lucide-react";
import { Button, EmptyState, SearchInput, Table, type Column } from "@/components/shell";
import { cat, enc, fmtStamp, isSystemCatalog, pathFor, send, type CatalogInfo } from "./api";
import { DropDialog } from "./DropDialog";
import { useCatalog } from "./context";
import { ActionsMenu, AsideRow, AsideSection, Description, DetailCard, IconBox, InlineValue, ObjectHeader, ShareMenu, TabBar, Tags, TableCard, TextMissing, TwoColumn, useTabParam } from "./kit";
import PermissionsPanel from "./PermissionsPanel";
import { LoadFailed, Loading, useAsync } from "./ui";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";

const TABS = ["Overview", "Details", "Permissions"] as const;
const SYSTEM_TABS = ["Overview", "Details"] as const; // the system catalog has no grants

/** "3 tables, 1 view" style summary of what a schema holds; empty schemas say so. */
function contents(s: CatalogInfo["schemas"][number]): string {
  const parts = [
    s.tables && `${s.tables} table${s.tables === 1 ? "" : "s"}`,
    s.views && `${s.views} view${s.views === 1 ? "" : "s"}`,
    s.volumes && `${s.volumes} volume${s.volumes === 1 ? "" : "s"}`,
    s.functions && `${s.functions} function${s.functions === 1 ? "" : "s"}`,
  ].filter(Boolean);
  return parts.length ? parts.join(", ") : "Empty";
}

/** Page for one catalog: its schemas, details and permissions. */
export default function CatalogView({ catalog }: { catalog: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const [dropping, setDropping] = useState(false);
  const { refresh, openCreate, tree, showSystem } = useCatalog();
  const canChange = useCanChange();
  const q = useAsync(() => cat<CatalogInfo>(`/catalogs/${enc(catalog)}?system=${showSystem}`), `${catalog}:${showSystem}`);
  const system = isSystemCatalog(catalog, q.data?.engine);
  const tabs: readonly (typeof TABS)[number][] = system ? SYSTEM_TABS : TABS;
  const [tab, setTab] = useTabParam(catalog, tabs, params.get("tab"));
  const [filter, setFilter] = useState("");

  if (q.error) return <LoadFailed message={q.error} />;
  if (!q.data) return <Loading />;
  const info = q.data;
  const reload = () => { q.reload(); refresh(); };
  const f = filter.trim().toLowerCase();
  const schemas = info.schemas.filter((s) => !f || s.name.toLowerCase().includes(f));

  const columns: Column<CatalogInfo["schemas"][number]>[] = [
    { key: "name", header: "Name", width: "34%", cell: (s) => (
      <span className="flex min-w-0 items-center gap-2"><IconBox kind="SCHEMA" size={24} /><Link href={pathFor(s.fqn)} title={s.name} className="truncate text-[var(--link)] hover:underline">{s.name}</Link></span>
    ) },
    { key: "contents", header: "Contents", width: "26%", cell: (s) => <span className="text-[var(--muted)]">{contents(s)}</span> },
    { key: "owner", header: "Owner", width: "20%", cell: (s) => s.owner },
    { key: "created", header: "Created at", cell: (s) => (s.created ? fmtStamp(s.created) : "") },
  ];

  return (
    <div>
      <ObjectHeader kind="CATALOG" name={info.name} fqn={info.fqn} parents={[]} favorite={info.favorite}
        tabs={<TabBar tabs={tabs} value={tab} onChange={setTab} />}
        actions={<>
          <ActionsMenu items={[
            { label: "Refresh", onSelect: reload },
            ...(tree?.can_create_catalog && !system ? [{ label: "Delete", danger: true, onSelect: () => setDropping(true) }] : []),
          ]} />
          {!system && <ShareMenu onPermissions={() => setTab("Permissions")} access={{ kind: "catalog", objectId: info.fqn }} />}
          {!system && <Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => openCreate("schema", catalog)}>Create schema</Button>}
        </>} />

      {tab === "Overview" && (
        <TwoColumn
          main={<>
            <Description label="catalog description" value={info.comment} onSave={async (text) => { await send("PUT", "/comment", { fqn: info.fqn, text }); reload(); }} />
            <TableCard toolbar={<>
              <SearchInput aria-label="Filter schemas" placeholder="Filter schemas" value={filter} onValueChange={setFilter} wrapperClassName="w-[225px]" />
              <span className="font-semibold">{schemas.length} schema{schemas.length === 1 ? "" : "s"}</span>
            </>}>
              <Table columns={columns} rows={schemas} rowKey={(s) => s.fqn}
                empty={<EmptyState compact art={f ? "search" : "folder"} title={f ? "No schemas match the filter" : "This catalog has no schemas"}
                  description={f ? undefined : "Schemas group tables, views, volumes and functions."} action={!f && <Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => openCreate("schema", catalog)}>Create schema</Button>} />} />
            </TableCard>
          </>}
          aside={<>
            <AsideSection title="About this catalog">
              <AsideRow label="Owner"><InlineValue label="owner" value={info.owner} onSave={async (owner) => { await send("PUT", "/owner", { fqn: info.fqn, owner }); reload(); }} /></AsideRow>
            </AsideSection>
            <AsideSection title="Tags" last><Tags fqn={info.fqn} tags={info.tags} keys={tree?.tag_keys ?? []} onChange={reload} /></AsideSection>
          </>} />
      )}

      {tab === "Details" && (
        <DetailCard title="About this catalog" rows={[
          ["Owner", info.owner],
          ["Catalog ID", info.id],
          ["Created at", info.created ? fmtStamp(info.created) : <TextMissing>Not tracked yet</TextMissing>],
          ["Updated at", info.modified ? fmtStamp(info.modified) : <TextMissing>Not tracked yet</TextMissing>],
          ["Storage location", info.storage ? <span className="mono break-all">{info.storage}</span> : <TextMissing>Managed by the {info.engine} engine</TextMissing>],
          ["Engine", info.engine ?? ""],
          ["Schemas", String(info.schemas.length)],
        ]} />
      )}

      {tab === "Permissions" && <PermissionsPanel fqn={info.fqn} />}
      {dropping && (
        <DropDialog title={`Delete catalog ${info.name}`} path={`/catalogs/${enc(catalog)}`} message={`This permanently deletes the catalog ${info.name}. It must hold no schemas.`}
          onClose={() => setDropping(false)} onDone={() => { setDropping(false); refresh(); router.push("/catalog"); }} />
      )}
    </div>
  );
}
