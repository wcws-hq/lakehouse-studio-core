// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { MoreVertical, Plus, Rocket } from "lucide-react";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import type { Principal } from "@/components/admin/types";
import { formatDate } from "@/components/workspace/ui";
import { Badge, Button, EmptyState, IconButton, IconTile, Menu, Page, PageHeader, SearchInput, Table, type Column, type SortState } from "@/components/shell";
import { Banner, CheckToggle, ColumnChooser, RUN_MODELS_REASON, TagPill, fmtAgo, linkCls, useCanRunModels, useFetch } from "../ui";
import { FeedbackLink } from "../FeedbackLink";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import type { Endpoint } from "./types";
import { DeleteEndpointDialog } from "./DeleteEndpointDialog";
import { StateBadge, endpointEditHref, endpointHref, isActive, modelHref, refLabel, toggleEndpoint } from "./shared";

type ColumnId = "name" | "state" | "entities" | "tags" | "task" | "created_by" | "modified" | "created" | "requests" | "latency";
const COLUMNS: { id: ColumnId; label: string }[] = [
  { id: "name", label: "Name" }, { id: "state", label: "State" }, { id: "entities", label: "Served entities" }, { id: "tags", label: "Tags" },
  { id: "task", label: "Task" }, { id: "created_by", label: "Created by" }, { id: "modified", label: "Last modified" },
  { id: "created", label: "Created" }, { id: "requests", label: "Requests (24h)" }, { id: "latency", label: "p50 latency" },
];
const DEFAULT_VISIBLE: ColumnId[] = ["name", "state", "entities", "tags", "task", "created_by", "modified"];
const SORT_KEY: Partial<Record<ColumnId, (e: Endpoint) => string | number>> = {
  name: (e) => e.name.toLowerCase(), state: (e) => e.status, task: (e) => e.task ?? "", created_by: (e) => e.created_by,
  modified: (e) => e.updated_at, created: (e) => e.created_at, requests: (e) => e.requests_24h,
};
const MAX_TAGS = 2;
const WIDTH: Partial<Record<ColumnId, string>> = { name: "17%", state: "11%", entities: "23%", tags: "17%", task: "12%", created_by: "12%", modified: "8%", created: "13%", requests: "12%", latency: "10%" };

export function ServingList() {
  const router = useRouter();
  const canChange = useCanChange(); // creating, editing, starting, sharing and deleting an endpoint are refused (403) to a read-only role
  const canRun = useCanRunModels(); // creating, starting and editing one also run the model's code: refused (403) without code.execute
  const [q, setQ] = useState("");
  const [mine, setMine] = useState(false);
  const [visible, setVisible] = useState<string[]>(DEFAULT_VISIBLE);
  const [sort, setSort] = useState<SortState>({ key: "modified", dir: "desc" });
  const [toDelete, setToDelete] = useState<Endpoint | null>(null);
  const [permsFor, setPermsFor] = useState<Endpoint | null>(null);
  const { data, error, reload } = useFetch<{ items: Endpoint[] }>("/api/serving", 3000);
  const me = useFetch<Principal>("/api/settings/whoami");

  const rows = useMemo(() => {
    const key = SORT_KEY[sort.key as ColumnId];
    const dir = sort.dir === "asc" ? 1 : -1;
    const needle = q.trim().toLowerCase();
    const filtered = (data?.items ?? []).filter((e) => e.name.toLowerCase().includes(needle) && (!mine || e.created_by === me.data?.username));
    return key ? [...filtered].sort((a, b) => (key(a) < key(b) ? -dir : key(a) > key(b) ? dir : 0)) : filtered;
  }, [data, q, mine, sort, me.data]);

  const cells: Record<ColumnId, (e: Endpoint) => ReactNode> = {
    name: (e) => (
      <Link href={endpointHref(e.name)} onClick={(ev) => ev.stopPropagation()} title={e.name} className="flex min-w-0 items-center gap-2.5 font-medium hover:underline">
        <IconTile icon={<Rocket />} hue="cyan" size="sm" /><span className="truncate">{e.name}</span>
      </Link>
    ),
    state: (e) => <StateBadge endpoint={e} />,
    entities: (e) => (
      <span title={`${e.model_name} ${refLabel(e)}`}>
        <Link href={modelHref(e.model_name)} onClick={(ev) => ev.stopPropagation()} className={linkCls}>{e.model_name}</Link>{" "}
        <span className="text-[var(--muted)]">{refLabel(e)}{e.ref_type === "alias" && e.resolved_version ? ` (v${e.resolved_version})` : ""}</span>
      </span>
    ),
    tags: (e) => {
      const tags = Object.entries(e.tags);
      if (tags.length === 0) return <span className="text-[var(--muted)]">-</span>;
      return (
        <span className="flex items-center gap-1 overflow-hidden">
          {tags.slice(0, MAX_TAGS).map(([k, v]) => <TagPill key={k} k={k} v={v} />)}
          {tags.length > MAX_TAGS && <span title={tags.slice(MAX_TAGS).map(([k, v]) => `${k}: ${v}`).join("\n")}><Badge>+{tags.length - MAX_TAGS}</Badge></span>}
        </span>
      );
    },
    task: (e) => (e.task ? <Badge tone={e.task === "Custom model" ? "neutral" : "violet"}>{e.task}</Badge> : "-"),
    created_by: (e) => e.created_by,
    modified: (e) => <span title={formatDate(e.updated_at)}>{fmtAgo(e.updated_at)}</span>,
    created: (e) => formatDate(e.created_at),
    requests: (e) => <span>{e.requests_24h}{e.errors_24h > 0 && <span className="text-[var(--err)]"> ({e.errors_24h} errors)</span>}</span>,
    latency: (e) => (e.p50_ms == null ? "-" : `${e.p50_ms.toFixed(0)} ms`),
  };

  const columns: Column<Endpoint>[] = [
    ...COLUMNS.filter((c) => visible.includes(c.id)).map((c) => ({ key: c.id, header: c.label, cell: cells[c.id], width: WIDTH[c.id], sortable: c.id in SORT_KEY })),
    {
      key: "actions", width: "48px", align: "right", header: <span className="sr-only">Actions</span>,
      cell: (e) => (
        <span onClick={(ev) => ev.stopPropagation()}>
          <Menu align="end" trigger={<IconButton label={`Actions for ${e.name}`} icon={<MoreVertical />} size="sm" tooltip={false} />} items={[
            { label: "Open", onSelect: () => router.push(endpointHref(e.name)) },
            ...(canChange ? [
              { label: "Edit configuration", disabled: !canRun, description: canRun ? undefined : "Needs code.execute", onSelect: () => router.push(endpointEditHref(e.name)) },
              { label: isActive(e) ? "Stop" : "Start", disabled: !isActive(e) && !canRun, description: !isActive(e) && !canRun ? "Needs code.execute" : undefined,
                onSelect: () => { void toggleEndpoint(e).then((ok) => { if (ok) reload(); }); } },
              { label: "Permissions", onSelect: () => setPermsFor(e) },
              { type: "separator" as const },
              { label: "Delete", danger: true, onSelect: () => setToDelete(e) },
            ] : []),
          ]} />
        </span>
      ),
    },
  ];

  const createReason = !canChange ? READ_ONLY_REASON : !canRun ? RUN_MODELS_REASON : undefined;
  const total = data?.items.length ?? 0;
  const empty = total === 0 ? (
    <EmptyState art="chart" title="No serving endpoints yet"
      description="Serve a registered model to get an HTTP endpoint with request logs and live metrics."
      action={<Button variant="primary" icon={<Plus />} href="/serving/new" disabled={createReason !== undefined} title={createReason}>Create serving endpoint</Button>} />
  ) : (
    <EmptyState art="search" title="No endpoints match" description="No endpoint matches the current filters."
      action={<Button onClick={() => { setQ(""); setMine(false); }}>Clear filters</Button>} />
  );

  return (
    <Page>
      <PageHeader icon={<Rocket />} iconHue="cyan" title="Serving endpoints"
        description={<>Run registered models as real-time HTTP services. <span className="ml-3 text-[13px]"><FeedbackLink area="Serving" /></span></>}
        actions={<Button variant="primary" icon={<Plus />} href="/serving/new" disabled={createReason !== undefined} title={createReason}>Create serving endpoint</Button>} />
      <Banner>
        Language models and provider endpoints are governed in <Link href="/ai-gateway" className={linkCls}>AI Gateway</Link>.
      </Banner>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={setQ} placeholder="Filter serving endpoints by name" wrapperClassName="w-[360px] max-w-full" />
        <CheckToggle checked={mine} onChange={setMine}>Owned by me</CheckToggle>
        <div className="ml-auto"><ColumnChooser columns={COLUMNS} visible={visible} onChange={setVisible} /></div>
      </div>
      <Table columns={columns} rows={rows} rowKey={(e) => e.name} sort={sort} onSort={setSort} onRowClick={(e) => router.push(endpointHref(e.name))}
        loading={!data && !error} error={error} empty={data ? empty : null} />

      {permsFor && <ObjectAccessDialog open kind="serving-endpoint" objectId={permsFor.name} title={permsFor.name} onClose={() => setPermsFor(null)} />}
      {toDelete && <DeleteEndpointDialog name={toDelete.name} onClose={() => setToDelete(null)} onDeleted={() => { setToDelete(null); reload(); }} />}
    </Page>
  );
}
