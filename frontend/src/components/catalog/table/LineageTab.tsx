// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { RefreshCw, Waypoints } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { Button, EmptyState, IconButton, SearchInput, Select, Table, type Column } from "@/components/shell";
import { ago, enc, type Overview } from "../api";
import { IconBox, TableCard } from "../kit";
import { ErrorBox, Loading, useAsync } from "../ui";

type LNode = { id: string; kind: string; name: string; fqn: string | null; schema: string | null; owner: string | null; updated_at: number | null; href: string; distance: number; direction: "focus" | "upstream" | "downstream" };
type Explore = { focus: string; nodes: LNode[] };

const DIRECTIONS = [{ value: "both", label: "Up and Downstream" }, { value: "up", label: "Upstream" }, { value: "down", label: "Downstream" }];
const RANGES = [{ value: "all", label: "All time" }, { value: "day", label: "Last day" }, { value: "week", label: "Last week" }, { value: "month", label: "Last month" }, { value: "quarter", label: "Last quarter" }, { value: "year", label: "Last year" }];
const ALL = "__all";

const kindLabel = (k: string) => (k === "vyx" ? "Vyx space" : k[0].toUpperCase() + k.slice(1));
const iconKind = (k: string) => (k === "view" ? "VIEW" : "TABLE");

/** Table-level lineage of this object from the lineage model: dbt dependencies, view definitions and the assets that read it. */
export default function LineageTab({ ov }: { ov: Overview }) {
  const [direction, setDirection] = useState("both");
  const [range, setRange] = useState("year");
  const [type, setType] = useState(ALL);
  const [filter, setFilter] = useState("");
  // Lineage is built from the default engine's tables; an object it has never seen simply has no lineage.
  const q = useAsync(() => api<Explore>(`/api/lineage/explore?node=${enc(ov.fqn)}&direction=${direction}&depth=10&range=${range}`)
    .catch((e: unknown) => { if (e instanceof ApiError && e.status === 404) return { focus: ov.fqn, nodes: [] }; throw e; }), `${ov.fqn}:${direction}:${range}`);

  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading label="Reading lineage..." />;
  const related = q.data.nodes.filter((n) => n.direction !== "focus");
  const types = [...new Set(related.map((n) => n.kind))].sort();
  const f = filter.trim().toLowerCase();
  const rows = related.filter((n) => (type === ALL || n.kind === type) && (!f || n.name.toLowerCase().includes(f) || (n.fqn ?? "").toLowerCase().includes(f)));

  const columns: Column<LNode>[] = [
    { key: "name", header: "Name", width: "40%", cell: (n) => (
      <span className="flex items-center gap-2">
        <IconBox kind={iconKind(n.kind)} size={24} />
        <span className="min-w-0">
          <Link href={n.href} className="block truncate text-[var(--link)] hover:underline">{n.name}</Link>
          {n.schema && <span className="block truncate text-[12px] text-[var(--muted)]">{n.schema}</span>}
        </span>
      </span>
    ) },
    { key: "direction", header: "Direction", width: "20%", cell: (n) => (n.direction === "upstream" ? "Upstream" : "Downstream") },
    { key: "type", header: "Type", width: "20%", cell: (n) => kindLabel(n.kind) },
    { key: "activity", header: "Last activity", cell: (n) => (n.updated_at ? ago(new Date(n.updated_at).toISOString()) : "") },
  ];

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <SearchInput aria-label="Filter lineage" placeholder="Filter lineage" value={filter} onValueChange={setFilter} wrapperClassName="w-[225px]" />
        <Select value={type} onChange={setType} aria-label="Asset type" className="w-[150px]"
          options={[{ value: ALL, label: "All assets" }, ...types.map((t) => ({ value: t, label: kindLabel(t) }))]} />
        <Select value={direction} onChange={setDirection} aria-label="Direction" className="w-[180px]" options={DIRECTIONS} />
        <Select value={range} onChange={setRange} aria-label="Time range" className="w-[140px]" options={RANGES} />
        <IconButton label="Refresh lineage" icon={<RefreshCw />} onClick={q.reload} />
        <Button className="ml-auto" icon={<Waypoints />} href={`/lineage?node=${enc(ov.fqn)}`}>See lineage graph</Button>
      </div>
      <TableCard><Table columns={columns} rows={rows} rowKey={(n) => n.id}
        empty={<EmptyState art={related.length === 0 ? "data" : "search"} title={related.length === 0 ? "No lineage recorded" : "Nothing matches the filters"}
          description={related.length === 0 ? "Nothing reads from or feeds this object in the dbt project, view definitions or saved assets for the selected range." : undefined} />} /></TableCard>
    </div>
  );
}
