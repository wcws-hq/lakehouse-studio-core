// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Button, Chip, EmptyState, SearchInput, Select, Table, type Column } from "@/components/shell";
import { cat, enc, fmtStamp, isSystemCatalog, pathFor, send, type ChildRow, type SchemaInfo } from "./api";
import { useCatalog } from "./context";
import { DropDialog } from "./DropDialog";
import { ActionsMenu, AsideRow, AsideSection, CreateButton, Description, DetailCard, IconBox, InlineValue, ObjectHeader, ShareMenu, TabBar, Tags, TableCard, TextMissing, TwoColumn, useTabParam } from "./kit";
import PermissionsPanel from "./PermissionsPanel";
import { LoadFailed, Loading, useAsync } from "./ui";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";

const TABS = ["Overview", "Details", "Permissions"] as const;
const SYSTEM_TABS = ["Overview", "Details"] as const; // the system schemas have no grants
type Pill = "tables" | "volumes" | "models" | "functions";
const SORTS = [
  { value: "name", label: "Name (A-Z)" }, { value: "name-desc", label: "Name (Z-A)" },
  { value: "created", label: "Newest first" }, { value: "created-asc", label: "Oldest first" }, { value: "opens", label: "Most opened" },
];
type Model = { name: string; short_name: string; location: string | null; owner_name: string | null; owner: string | null; creation_time: number; description: string };
type Row = ChildRow & { kind: string; href: string };

/** Page for one schema: tables, volumes, models and functions, plus details and permissions. */
export default function SchemaView({ catalog, schema }: { catalog: string; schema: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const { refresh, openCreate, tree } = useCatalog();
  const canChange = useCanChange();
  const fqn = `${catalog}.${schema}`;
  const q = useAsync(() => cat<SchemaInfo>(`/schemas/${enc(catalog)}/${enc(schema)}`), fqn);
  const system = isSystemCatalog(catalog, q.data?.engine);
  const tabs: readonly (typeof TABS)[number][] = system ? SYSTEM_TABS : TABS;
  const [tab, setTab] = useTabParam(fqn, tabs, params.get("tab"));
  const [pill, setPill] = useState<Pill>("tables");
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState("name");
  const [dropping, setDropping] = useState(false);
  const models = useAsync(() => api<{ items: Model[] }>("/api/models"), "models");

  const mine = useMemo(() => (models.data?.items ?? []).filter((m) => m.location === fqn), [models.data, fqn]);
  const info = q.data;
  const rows: Row[] = useMemo(() => {
    if (!info) return [];
    const base: Row[] = pill === "tables" ? info.tables.map((t) => ({ ...t, kind: t.kind, href: pathFor(t.fqn) }))
      : pill === "volumes" ? info.volumes.map((v) => ({ ...v, kind: "VOLUME", href: pathFor(v.fqn) }))
      : pill === "functions" ? info.functions.map((v) => ({ ...v, kind: "FUNCTION", href: pathFor(v.fqn) }))
      : mine.map((m) => ({ name: m.short_name, fqn: m.name, owner: m.owner_name ?? m.owner ?? "", comment: m.description || null, created: new Date(m.creation_time).toISOString(), opens: 0, kind: "MODEL", href: `/models/${encodeURIComponent(m.name)}` }));
    const f = filter.trim().toLowerCase();
    const list = base.filter((r) => !f || r.name.toLowerCase().includes(f));
    const by: Record<string, (a: Row, b: Row) => number> = {
      name: (a, b) => a.name.localeCompare(b.name), "name-desc": (a, b) => b.name.localeCompare(a.name),
      created: (a, b) => (b.created ?? "").localeCompare(a.created ?? ""), "created-asc": (a, b) => (a.created ?? "").localeCompare(b.created ?? ""),
      opens: (a, b) => b.opens - a.opens || a.name.localeCompare(b.name),
    };
    return list.sort(by[sort]);
  }, [info, pill, mine, filter, sort]);

  if (q.error) return <LoadFailed message={q.error} />;
  if (!info) return <Loading />;
  const reload = () => { q.reload(); refresh(); };
  const counts: Record<Pill, number | null> = { tables: info.tables.length, volumes: info.volumes.length, models: models.data ? mine.length : null, functions: info.functions.length };
  const label: Record<Pill, string> = { tables: "Tables", volumes: "Volumes", models: "Models", functions: "Functions" };

  const columns: Column<Row>[] = [
    { key: "name", header: "Name", width: "30%", cell: (r) => (
      <span className="flex min-w-0 items-center gap-2"><IconBox kind={r.kind} size={24} /><Link href={r.href} title={r.name} className="truncate text-[var(--link)] hover:underline">{r.name}</Link></span>
    ) },
    { key: "owner", header: "Owner", width: "16%", cell: (r) => r.owner },
    { key: "created", header: "Created at", width: "26%", cell: (r) => (r.created ? fmtStamp(r.created) : "") },
    { key: "comment", header: "Comment", cell: (r) => <span className="text-[var(--muted)]" title={r.comment ?? undefined}>{r.comment ?? ""}</span> },
  ];
  const empty: Record<Pill, { title: string; description: string; action?: React.ReactNode }> = {
    tables: { title: "No tables in this schema", description: "Create a table, or load data with ingestion or dbt.", action: <Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => openCreate("table", catalog, schema)}>Create table</Button> },
    volumes: { title: "No volumes in this schema", description: "A volume stores files such as CSV, JSON, images or models.", action: <Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => openCreate("volume", catalog, schema)}>Create volume</Button> },
    models: { title: "No registered models in this schema", description: "Models registered under this schema show up here.", action: <Button href="/models?create=1">Create model</Button> },
    functions: { title: "No user-defined functions in this schema", description: "Functions created with CREATE FUNCTION or CREATE MACRO in the SQL editor appear here." },
  };

  return (
    <div>
      <ObjectHeader kind="SCHEMA" name={schema} fqn={fqn} parents={[catalog]} favorite={info.favorite}
        tabs={<TabBar tabs={tabs} value={tab} onChange={setTab} />}
        actions={<>
          <ActionsMenu items={[{ label: "Refresh", onSelect: reload }, ...(system ? [] : [{ label: "Delete", danger: true, onSelect: () => setDropping(true) }])]} />
          {!system && <ShareMenu onPermissions={() => setTab("Permissions")} access={{ kind: "schema", objectId: fqn }} />}
          {!system && <CreateButton items={[
            { label: "Table", onSelect: () => openCreate("table", catalog, schema) },
            { label: "Volume", onSelect: () => openCreate("volume", catalog, schema) },
          ]} />}
        </>} />

      {tab === "Overview" && (
        <TwoColumn
          main={<>
            <Description label="schema description" value={info.comment} onSave={async (text) => { await send("PUT", "/comment", { fqn, text }); reload(); }} />
            <TableCard toolbar={<>
              <SearchInput aria-label={`Filter ${label[pill].toLowerCase()}`} placeholder={`Filter ${label[pill].toLowerCase()}`} value={filter} onValueChange={setFilter} wrapperClassName="w-[225px]" />
              <div role="group" aria-label="Kind of object" className="flex flex-wrap gap-1.5">
                {(Object.keys(label) as Pill[]).map((p) => (
                  <Chip key={p} selected={pill === p} onClick={() => setPill(p)} className="h-7 px-2.5 text-[12px]">
                    {label[p]}{counts[p] !== null && <span className="text-[var(--muted)]">{counts[p]}</span>}
                  </Chip>
                ))}
              </div>
              <Select value={sort} onChange={setSort} options={SORTS} aria-label="Sort" className="ml-auto min-w-[112px]" placeholder="Sort" />
            </>}>
              <Table columns={columns} rows={rows} rowKey={(r) => r.fqn}
                empty={<EmptyState compact art={filter.trim() ? "search" : "folder"} title={filter.trim() ? "Nothing matches the filter" : empty[pill].title}
                  description={filter.trim() ? undefined : empty[pill].description} action={filter.trim() ? undefined : empty[pill].action} />} />
            </TableCard>
          </>}
          aside={<>
            <AsideSection title="About this schema">
              <AsideRow label="Owner"><InlineValue label="owner" value={info.owner} onSave={async (owner) => { await send("PUT", "/owner", { fqn, owner }); reload(); }} /></AsideRow>
            </AsideSection>
            <AsideSection title="Tags" last><Tags fqn={fqn} tags={info.tags} keys={tree?.tag_keys ?? []} onChange={reload} /></AsideSection>
          </>} />
      )}

      {tab === "Details" && (
        <DetailCard title="About this schema" rows={[
          ["Owner", info.owner],
          ["Catalog", <Link key="c" href={pathFor(catalog)} className="text-[var(--link)] hover:underline">{catalog}</Link>],
          ["Schema ID", info.id],
          ["Created at", info.created ? fmtStamp(info.created) : <TextMissing>Not tracked yet</TextMissing>],
          ["Updated at", info.modified ? fmtStamp(info.modified) : <TextMissing>Not tracked yet</TextMissing>],
          ["Engine", info.engine ?? ""],
          ["Contents", `${info.tables.length} tables and views, ${info.volumes.length} volumes, ${info.functions.length} functions`],
        ]} />
      )}

      {tab === "Permissions" && <PermissionsPanel fqn={fqn} />}

      {dropping && (
        <DropDialog title={`Delete schema ${schema}`} path={`/schemas/${enc(catalog)}/${enc(schema)}`}
          message={`This deletes the schema ${fqn}. The engine refuses if it still contains tables.`}
          onClose={() => setDropping(false)} onDone={() => { setDropping(false); refresh(); router.push(pathFor(catalog)); }} />
      )}
    </div>
  );
}
