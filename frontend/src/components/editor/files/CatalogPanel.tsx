// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useMemo, useState, type DragEvent } from "react";
import { Building2, Check, ChevronDown, ChevronRight, Database, Eye, Library, Plus, RotateCw, Share2, SlidersHorizontal, Table2, X } from "lucide-react";
import { api } from "@/app/lib";
import { ColumnGlyph } from "@/components/grid";
import { CONNECTED_HREF } from "@/components/marketplace/Header";
import { EmptyState, IconButton, IconTile, Menu, SearchInput, Skeleton, cx, type MenuEntry } from "@/components/shell";
import type { CatalogColumn } from "@/components/sql/completion";
import type { Catalog } from "@/components/sql/useCatalog";

type Props = {
  catalog: Catalog;
  /** Called with a qualified table name or a column name when its row is clicked. */
  onInsert: (text: string) => void;
  onClose: () => void;
};

type TableKind = "" | "table" | "view";
type Provider = { id: string; name: string };

const ROW = "flex h-7 w-full items-center gap-1 pr-2 text-left hover:bg-[var(--hover)]";
const TYPE_OPTIONS: { value: TableKind; label: string }[] = [
  { value: "", label: "All" },
  { value: "table", label: "Tables" },
  { value: "view", label: "Views" },
];

const isView = (type: string) => type.toUpperCase().includes("VIEW");
const dragText = (text: string) => (e: DragEvent) => {
  e.dataTransfer.setData("text/plain", text);
  e.dataTransfer.effectAllowed = "copy";
};

function Chevron({ open }: { open: boolean }) {
  return <span className="grid size-5 shrink-0 place-items-center text-[var(--muted)]">{open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>;
}

function TableNode({ schema, name, view, catalog, onInsert, depth }: {
  schema: string; name: string; view: boolean; catalog: Catalog; onInsert: (t: string) => void; depth: number;
}) {
  const [columns, setColumns] = useState<CatalogColumn[] | null>(null);
  const [open, setOpen] = useState(false);
  const qualified = schema === catalog.defaultSchema ? name : `${schema}.${name}`;
  const inset = (depth + 1) * 16 + 20;
  const loadColumns = catalog.columns;

  useEffect(() => {
    if (open && columns === null) void loadColumns(schema, name).then(setColumns);
  }, [open, columns, loadColumns, schema, name]);

  const Icon = view ? Eye : Table2;
  return (
    <div>
      <div className={ROW} style={{ paddingLeft: depth * 16 + 8 }}>
        <button type="button" onClick={() => setOpen(!open)} aria-label={open ? `Collapse ${name}` : `Expand ${name}`}><Chevron open={open} /></button>
        <button type="button" draggable onDragStart={dragText(qualified)} onClick={() => onInsert(qualified)} title={`Insert ${qualified}`} className="flex min-w-0 flex-1 items-center gap-1.5">
          <Icon size={14} className={cx("shrink-0", view ? "text-[var(--accent-4)]" : "text-[var(--accent)]")} /><span className="truncate">{name}</span>
        </button>
      </div>
      {open && columns === null && <div className="flex h-7 items-center text-[var(--muted)]" style={{ paddingLeft: inset }}>Loading...</div>}
      {open && columns?.map((c) => (
        <button key={c.name} type="button" draggable onDragStart={dragText(c.name)} onClick={() => onInsert(c.name)} title={`Insert ${c.name} (${c.type})`} className={ROW} style={{ paddingLeft: inset }}>
          <ColumnGlyph type={c.type} /><span className="min-w-0 flex-1 truncate">{c.name}</span><span className="shrink-0 text-[11px] text-[var(--muted)]">{c.type}</span>
        </button>
      ))}
      {open && columns?.length === 0 && <div className="flex h-7 items-center text-[var(--muted)]" style={{ paddingLeft: inset }}>No columns</div>}
    </div>
  );
}

/** Catalog browser side panel: organization catalogs, schemas, tables and columns, plus connected Delta Sharing providers. */
export default function CatalogPanel({ catalog, onInsert, onClose }: Props) {
  const [filter, setFilter] = useState("");
  const [kind, setKind] = useState<TableKind>("");
  const [scope, setScope] = useState<string | null>(null);
  const [open, setOpen] = useState<string[]>(["org"]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const needle = filter.trim().toLowerCase();
  const searching = needle !== "" || kind !== "";

  useEffect(() => {
    let live = true;
    api<{ items: Provider[] }>("/api/marketplace/providers")
      .then((r) => { if (live) setProviders(r.items); })
      .catch(() => { if (live) setProviders([]); });
    return () => { live = false; };
  }, []);

  const byCatalog = useMemo(() => {
    const m = new Map<string, string[]>();
    for (const r of catalog.schemaRows) m.set(r.catalog, [...(m.get(r.catalog) ?? []), r.schema]);
    return [...m.entries()];
  }, [catalog.schemaRows]);
  const toggle = (k: string) => setOpen((o) => (o.includes(k) ? o.filter((x) => x !== k) : [...o, k]));
  const isOpen = (k: string) => searching || open.includes(k);
  const scopeName = scope && byCatalog.some(([c]) => c === scope) ? scope : null;

  const scopeEntries: MenuEntry[] = [
    { label: "Catalog", icon: <Building2 />, trailing: scopeName === null ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => setScope(null) },
    { type: "separator" },
    ...byCatalog.map(([c]): MenuEntry => ({ label: c, icon: <Library />, trailing: scopeName === c ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => setScope(c) })),
  ];

  const shownCatalogs = byCatalog.filter(([c]) => scopeName === null || c === scopeName);
  const rendered = shownCatalogs.map(([cat, schemas]) => {
    const schemaNodes = schemas.map((s) => ({
      s,
      tables: (catalog.tables[s] ?? []).filter((t) => (!needle || t.name.toLowerCase().includes(needle) || s.toLowerCase().includes(needle)) && (kind === "" || isView(t.type) === (kind === "view"))),
    })).filter((x) => !searching || x.tables.length > 0);
    return { cat, schemaNodes };
  }).filter((c) => !searching || c.schemaNodes.length > 0);

  const shownProviders = providers.filter((p) => !needle || p.name.toLowerCase().includes(needle));
  const showShares = scopeName === null && kind === "" && shownProviders.length > 0;

  return (
    <div className="flex h-full min-h-0 w-[270px] shrink-0 flex-col bg-[var(--bg)]">
      <div className="flex h-12 shrink-0 items-center gap-1 border-b border-[var(--divider)] pl-3 pr-2">
        <IconTile icon={<Library />} hue="violet" size="sm" className="mr-1.5" />
        <span className="flex-1 font-semibold">Catalog</span>
        <IconButton label="Refresh catalog" icon={<RotateCw />} size="sm" onClick={catalog.refresh} />
        <Menu align="end" items={[
          { label: "Add or upload data", href: "/ingestion" },
          { label: "Open catalog explorer", href: "/catalog" },
        ]} trigger={<IconButton label="Add" icon={<Plus />} size="sm" />} />
        <IconButton label="Close panel" icon={<X />} size="sm" onClick={onClose} />
      </div>

      <div className="shrink-0 px-2 pb-2">
        <Menu items={scopeEntries} width={240} trigger={
          <button type="button" aria-label={`Catalog scope: ${scopeName ?? "all catalogs"}`} className="flex h-7 items-center gap-1.5 rounded px-1.5 hover:bg-[var(--hover)]">
            {scopeName ? <Library size={14} className="text-[var(--muted)]" /> : <Building2 size={14} className="text-[var(--muted)]" />}
            <span className="max-w-[180px] truncate">{scopeName ?? "Catalog"}</span>
            <ChevronDown size={14} className="text-[var(--muted)]" />
          </button>
        } />
      </div>

      <div className="flex shrink-0 items-center gap-1 px-2 pb-2">
        <SearchInput value={filter} onValueChange={setFilter} placeholder="Type to search" aria-label="Search catalog" wrapperClassName="min-w-0 flex-1" />
        <Menu align="end" items={TYPE_OPTIONS.map((o): MenuEntry => ({ label: o.label, trailing: kind === o.value ? <Check size={16} className="ml-4" /> : undefined, onSelect: () => setKind(o.value) }))}
          trigger={<IconButton label={kind ? `Filter: ${kind === "view" ? "Views" : "Tables"}` : "Filter by type"} icon={<SlidersHorizontal />} active={kind !== ""} />} />
      </div>

      <div role="group" aria-label="Catalog tree" className="min-h-0 flex-1 overflow-auto pb-3">
        {catalog.error && <div role="alert" className="mx-2 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{catalog.error}</div>}
        {!catalog.error && catalog.loading && (
          <div role="status" aria-label="Loading catalog" className="flex flex-col gap-2 px-3 py-1">
            {[60, 78, 48, 70].map((w, i) => <div key={i} className="flex items-center gap-2"><Skeleton className="size-4" /><Skeleton className="h-3" style={{ width: `${w}%` }} /></div>)}
          </div>
        )}

        {!catalog.loading && !catalog.error && (
          <>
            <button type="button" aria-expanded={isOpen("org")} onClick={() => toggle("org")} className={ROW} style={{ paddingLeft: 4 }}>
              <Chevron open={isOpen("org")} /><span className="truncate font-medium">My organization</span>
            </button>
            {isOpen("org") && rendered.map(({ cat, schemaNodes }) => {
              const catKey = `c:${cat}`;
              return (
                <div key={cat}>
                  <button type="button" aria-expanded={isOpen(catKey)} onClick={() => toggle(catKey)} className={ROW} style={{ paddingLeft: 20 }}>
                    <Chevron open={isOpen(catKey)} /><Library size={14} className="shrink-0 text-[var(--accent-2)]" /><span className="truncate">{cat}</span>
                  </button>
                  {isOpen(catKey) && schemaNodes.map(({ s, tables }) => {
                    const key = `s:${cat}.${s}`;
                    return (
                      <div key={key}>
                        <button type="button" aria-expanded={isOpen(key)} onClick={() => toggle(key)} className={ROW} style={{ paddingLeft: 36 }}>
                          <Chevron open={isOpen(key)} /><Database size={14} className="shrink-0 text-[var(--accent-3)]" /><span className="truncate">{s}</span>
                          <span className="ml-auto text-[11px] text-[var(--muted)]">{tables.length}</span>
                        </button>
                        {isOpen(key) && tables.map((t) => <TableNode key={t.name} schema={s} name={t.name} view={isView(t.type)} catalog={catalog} onInsert={onInsert} depth={3} />)}
                        {isOpen(key) && tables.length === 0 && <div className="flex h-7 items-center text-[var(--muted)]" style={{ paddingLeft: 84 }}>No tables</div>}
                      </div>
                    );
                  })}
                </div>
              );
            })}
            {isOpen("org") && rendered.length === 0 && <EmptyState compact art="search" title={searching ? "Nothing matches your search" : "No catalogs found"} description={searching ? "Try another name or clear the type filter." : "Catalogs created in Catalog Explorer appear here."} />}

            {showShares && (
              <>
                <button type="button" aria-expanded={isOpen("shares")} onClick={() => toggle("shares")} className={ROW} style={{ paddingLeft: 4 }}>
                  <Chevron open={isOpen("shares")} /><span className="truncate font-medium">Shares received</span>
                </button>
                {isOpen("shares") && shownProviders.map((p) => (
                  <Link key={p.id} href={CONNECTED_HREF} title={`${p.name}: open connected providers`} className={ROW} style={{ paddingLeft: 36 }}>
                    <Share2 size={14} className="shrink-0 text-[var(--accent-4)]" /><span className="truncate">{p.name}</span>
                  </Link>
                ))}
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}
