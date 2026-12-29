// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { ChevronDown, Clock, Download, LibraryBig, Lightbulb, Plus, Search, Share2, Star } from "lucide-react";
import { Button, Chip, EmptyState, Input, Menu, PageHeader, Table, type Column, type EmptyArtKind } from "@/components/shell";
import { ago, cat, pathFor, type Item } from "./api";
import { useCatalog } from "./context";
import { IconBox, KindBadge } from "./kit";
import { ErrorBox, useAsync } from "./ui";
import SharedByMe from "@/components/sharing/SharedByMe";
import SharedWithMe from "@/components/sharing/SharedWithMe";
import { LearnMore } from "@/components/help/LearnMore";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";

type ListTab = { id: "suggested" | "favorites" | "recents"; label: string; icon: React.ReactNode; col: string; empty: string; hint: string; art: EmptyArtKind };

const TABS: ListTab[] = [
  { id: "suggested", label: "Suggested", icon: <Lightbulb />, col: "Reason for suggestion", empty: "Nothing to suggest yet", hint: "Create a table or load some data and it will be suggested here.", art: "data" },
  { id: "favorites", label: "Favorites", icon: <Star />, col: "Added", empty: "No favorites yet", hint: "Use the star on any catalog, schema or table to pin it here.", art: "list" },
  { id: "recents", label: "Recents", icon: <Clock />, col: "Last opened", empty: "Nothing opened yet", hint: "Objects you open from the tree show up here.", art: "list" },
];

/** Delta Sharing views: what this workspace shares with others, and what others share with it (through the marketplace). */
const SHARED_TABS = [
  { id: "shared-by-me", label: "Shared by me", icon: <Share2 /> },
  { id: "shared-with-me", label: "Shared with me", icon: <Download /> },
] as const;

const KIND_LABEL: Record<string, string> = { CATALOG: "Catalog", SCHEMA: "Schema", TABLE: "Table", VIEW: "View", VOLUME: "Volume", FUNCTION: "Function" };

export default function Landing() {
  const { openCreate, tree } = useCatalog();
  const canChange = useCanChange();
  const [tab, setTab] = useState<ListTab["id"] | (typeof SHARED_TABS)[number]["id"]>("suggested");
  const [filter, setFilter] = useState("");
  const cur = TABS.find((t) => t.id === tab);
  const q = useAsync(() => (cur ? cat<Item[]>(`/${cur.id}`) : Promise.resolve([] as Item[])), cur?.id ?? "shared");
  const f = filter.trim().toLowerCase();
  const items = (q.data ?? []).filter((i) => !f || i.fqn.toLowerCase().includes(f));

  const columns: Column<Item>[] = [
    {
      key: "name", header: "Name", width: "48%", cell: (i) => (
        <div className="flex min-w-0 items-center gap-3 py-0.5">
          <IconBox kind={i.kind} />
          <div className="min-w-0">
            <Link href={pathFor(i.fqn)} title={i.name} className="block truncate text-[var(--link)] hover:underline">{i.name}</Link>
            <div className="truncate text-[12px] text-[var(--muted)]">{i.kind === "CATALOG" ? "Catalog" : i.kind === "SCHEMA" ? i.catalog : `${i.catalog}.${i.schema}`}</div>
          </div>
        </div>
      ),
    },
    {
      key: "reason", header: cur?.col, width: "32%",
      cell: (i) => tab === "suggested" ? (i.reason === "You viewed" && i.ts ? `You viewed \u2022 ${ago(i.ts)}` : i.reason) : i.ts ? ago(i.ts) : "",
    },
    { key: "type", header: "Type", cell: (i) => <KindBadge kind={i.kind}>{KIND_LABEL[i.kind] ?? i.kind}</KindBadge> },
  ];

  return (
    <div className="pt-4">
      <PageHeader icon={<LibraryBig />} iconHue="violet" title="Catalog" description="Browse your catalogs, schemas, tables, volumes and functions, and manage who can use them."
        actions={<>
          <LearnMore doc="catalog" anchor="browsing-the-catalog" />
          <Menu align="end" trigger={<Button variant="primary" icon={<Plus />} iconRight={<ChevronDown />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}>Create</Button>} items={[
            ...(tree?.can_create_catalog ? [{ label: "Catalog", onSelect: () => openCreate("catalog") }] : []),
            { label: "Schema", onSelect: () => openCreate("schema") },
            { label: "Table", onSelect: () => openCreate("table") },
            ...(tree?.engine === "duckdb" ? [{ label: "Delta table", onSelect: () => openCreate("delta") }] : []),
            { label: "Volume", onSelect: () => openCreate("volume") },
          ]} />
        </>} />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <div role="group" aria-label="What to list" className="flex flex-wrap gap-2">
          {TABS.map((t) => <Chip key={t.id} selected={t.id === tab} icon={t.icon} onClick={() => setTab(t.id)}>{t.label}</Chip>)}
          {SHARED_TABS.map((t) => <Chip key={t.id} selected={t.id === tab} icon={t.icon} onClick={() => setTab(t.id)}>{t.label}</Chip>)}
        </div>
        {cur && <Input aria-label="Filter" placeholder="Filter" value={filter} onChange={(e) => setFilter(e.target.value)} wrapperClassName="ml-auto w-[220px]" leading={<Search />} />}
      </div>
      {tab === "shared-by-me" ? <SharedByMe /> : tab === "shared-with-me" ? <SharedWithMe /> : q.error ? <ErrorBox message={q.error} /> : (
        <Table columns={columns} rows={items} rowKey={(i) => i.fqn} loading={!q.data}
          empty={<EmptyState compact art={f ? "search" : cur?.art} title={f ? "No matches" : cur?.empty} description={f ? "Try a different name." : cur?.hint} />} />
      )}
    </div>
  );
}
