// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { ArrowDownToLine, ArrowUpFromLine, Database, FlaskConical, Server } from "lucide-react";
import { Badge, EmptyState, IconTile, SearchInput, Select, Skeleton, Table, type Column, type Hue } from "@/components/shell";
import { ErrorBox } from "../ui";
import { ago, catalogHref, endpointHref, runHref, useCatalogLocations, versionHref, type LineageRow } from "./shared";

type Kind = "run" | "dataset" | "endpoint";
type Entry = { key: string; kind: Kind; direction: "up" | "down"; label: string; href: string | null; sub: string | null; versions: string[]; activity: number | null };

const KIND_LABEL: Record<Kind, string> = { run: "Run", dataset: "Dataset", endpoint: "Serving endpoint" };
const KIND_ICON = { run: FlaskConical, dataset: Database, endpoint: Server };
const KIND_HUE: Record<Kind, Hue> = { run: "blue", dataset: "cyan", endpoint: "violet" };

/** Upstream runs and datasets plus downstream serving endpoints of the given versions, merged by asset. */
function entriesOf(rows: LineageRow[], known: Set<string>): Entry[] {
  const out = new Map<string, Entry>();
  const add = (e: Omit<Entry, "versions">, version: string) => {
    const cur = out.get(e.key);
    if (cur) { if (!cur.versions.includes(version)) cur.versions.push(version); } else out.set(e.key, { ...e, versions: [version] });
  };
  for (const r of rows) {
    if (r.run) add({ key: `run:${r.run.run_id}`, kind: "run", direction: "up", label: r.run.name || r.run.run_id, href: runHref(r.run.experiment_id, r.run.run_id), sub: r.run.experiment_name, activity: r.run.end_time }, r.version);
    for (const d of r.datasets) {
      const parts = (d.table ?? "").split(".");
      const linked = d.table && parts.length === 3 && known.has(d.table);
      add({ key: `dataset:${d.name}:${d.digest ?? ""}`, kind: "dataset", direction: "up", label: d.name, href: linked ? catalogHref(...parts) : null, sub: d.context, activity: null }, r.version);
    }
    for (const e of r.endpoints) add({ key: `endpoint:${e.name}`, kind: "endpoint", direction: "down", label: e.name, href: endpointHref(e.name), sub: e.desired_state === "running" ? "Running" : "Stopped", activity: null }, r.version);
  }
  return [...out.values()];
}

export function LineageTab({ model, rows, error, single }: { model: string; rows: LineageRow[] | null; error: string | null; single?: boolean }) {
  const known = useCatalogLocations();
  const [q, setQ] = useState("");
  const [kind, setKind] = useState<Kind | "all">("all");
  const [dir, setDir] = useState<"both" | "up" | "down">("both");
  const entries = useMemo(() => (rows ? entriesOf(rows, known) : []), [rows, known]);
  const shown = entries.filter((e) => (kind === "all" || e.kind === kind) && (dir === "both" || e.direction === dir) && e.label.toLowerCase().includes(q.trim().toLowerCase()));

  const columns: Column<Entry>[] = [
    {
      key: "name", header: "Name",
      cell: (e) => {
        const Icon = KIND_ICON[e.kind];
        return (
          <span className="flex min-w-0 items-center gap-2.5">
            <IconTile icon={<Icon />} hue={KIND_HUE[e.kind]} size="sm" />
            {e.href ? <Link href={e.href} className="truncate text-[var(--link)] hover:underline" title={e.label}>{e.label}</Link> : <span className="truncate" title={e.label}>{e.label}</span>}
          </span>
        );
      },
    },
    { key: "type", header: "Type", width: "16%", cell: (e) => KIND_LABEL[e.kind] },
    {
      key: "direction", header: "Direction", width: "16%",
      cell: (e) => (e.direction === "up" ? <Badge tone="info" icon={<ArrowUpFromLine />}>Upstream</Badge> : <Badge tone="violet" icon={<ArrowDownToLine />}>Downstream</Badge>),
    },
    {
      key: "details", header: single ? "Details" : "Versions",
      cell: (e) => (single ? (e.sub ?? "-") : e.versions.map((v, i) => <span key={v}>{i > 0 && ", "}<Link href={versionHref(model, v)} className="text-[var(--link)] hover:underline">v{v}</Link></span>)),
    },
    { key: "activity", header: "Last activity", width: "16%", cell: (e) => (e.activity ? ago(e.activity) : "-") },
  ];

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={setQ} placeholder="Filter lineage" wrapperClassName="w-[220px]" />
        <Select<Kind | "all"> value={kind} onChange={setKind} className="w-[170px]" aria-label="Asset type" options={[
          { value: "all", label: "All assets" }, { value: "run", label: "Runs" }, { value: "dataset", label: "Datasets" }, { value: "endpoint", label: "Serving endpoints" }]} />
        <Select<"both" | "up" | "down"> value={dir} onChange={setDir} className="w-[200px]" aria-label="Direction" options={[
          { value: "both", label: "Up and downstream" }, { value: "up", label: "Upstream" }, { value: "down", label: "Downstream" }]} />
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {!rows && !error && <Skeleton className="h-24 w-full" />}
      {rows && (
        <Table columns={columns} rows={shown} rowKey={(e) => e.key}
          empty={<EmptyState compact art={entries.length === 0 ? "data" : "search"} title={entries.length === 0 ? "No lineage yet" : "No assets match"}
            description={entries.length === 0
              ? "Lineage appears when a version is registered from a run, and when a serving endpoint serves a version."
              : "Change the filters to see other upstream or downstream assets."} />} />
      )}
    </div>
  );
}
