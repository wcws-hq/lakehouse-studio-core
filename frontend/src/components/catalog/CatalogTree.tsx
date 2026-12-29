// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Check, ChevronDown, ChevronRight, Clock, Copy, Filter, FoldVertical, MoreVertical, Plus, RefreshCw, Settings, Star, User } from "lucide-react";
import Link from "next/link";
import { Badge, IconButton, Input, Menu, Spinner, StatusDot, copyText, cx, type MenuEntry } from "@/components/shell";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { cat, pathFor, type Item, type Tree } from "./api";
import { KindIcon } from "./kit";
import type { CreateKind } from "./context";

type Row = { key: string; depth: number; label: string; kind: "ORG" | "GROUP" | "CATALOG" | "SCHEMA" | "TABLE" | "VIEW" | "VOLUME" | "FUNCTION"; fqn?: string; expandable: boolean };
type Filters = { types: Set<string>; tags: Set<string>; owners: Set<string> };
const TYPES = [["TABLE", "Tables"], ["VIEW", "Views"], ["VOLUME", "Volumes"], ["FUNCTION", "Functions"]] as const;
type Meta = { owner: string; tags: { key: string }[] };

/** Flatten the tree into visible rows, honouring search text, filters and expand state. */
function buildRows(tree: Tree, q: string, f: Filters, isOpen: (key: string) => boolean): Row[] {
  const query = q.trim().toLowerCase();
  const objectFilters = f.types.size + f.tags.size + f.owners.size > 0;
  const active = query !== "" || objectFilters;
  const open = (key: string) => active || isOpen(key);
  const has = (s: string) => s.toLowerCase().includes(query);
  const passes = (kind: string, name: string, m: Meta, ctx: boolean) =>
    (f.types.size === 0 || f.types.has(kind))
    && (f.tags.size === 0 || m.tags.some((t) => f.tags.has(t.key)))
    && (f.owners.size === 0 || f.owners.has(m.owner))
    && (!query || ctx || has(name));

  const out: Row[] = [{ key: "org", depth: 0, label: "My organization", kind: "ORG", expandable: true }];
  if (!open("org")) return out;
  for (const c of tree.catalogs) {
    const catalogBlock: Row[] = [];
    for (const s of c.schemas) {
      const ctx = !objectFilters && (has(c.name) || has(s.name)) && query !== "";
      const groups = [
        { id: "tables", label: "Tables", items: s.tables.filter((t) => passes(t.type, t.name, t, ctx)).map((t) => ({ name: t.name, kind: t.type as Row["kind"] })) },
        { id: "volumes", label: "Volumes", items: s.volumes.filter((v) => passes("VOLUME", v.name, v, ctx)).map((v) => ({ name: v.name, kind: "VOLUME" as const })) },
        { id: "functions", label: "Functions", items: s.functions.filter((x) => passes("FUNCTION", x.name, x, ctx)).map((x) => ({ name: x.name, kind: "FUNCTION" as const })) },
      ].filter((g) => g.items.length > 0 || (g.id === "tables" && !active));
      const schemaMatches = !objectFilters && query !== "" && has(s.name);
      if (active && groups.length === 0 && !schemaMatches) continue;
      const sKey = `s:${c.name}.${s.name}`;
      catalogBlock.push({ key: sKey, depth: 2, label: s.name, kind: "SCHEMA", fqn: `${c.name}.${s.name}`, expandable: true });
      if (!open(sKey)) continue;
      for (const g of groups) {
        const gKey = `g:${c.name}.${s.name}:${g.id}`;
        catalogBlock.push({ key: gKey, depth: 3, label: `${g.label} (${g.items.length})`, kind: "GROUP", expandable: g.items.length > 0 });
        if (!open(gKey)) continue;
        for (const it of g.items) {
          const fqn = `${c.name}.${s.name}.${it.name}`;
          catalogBlock.push({ key: `o:${fqn}`, depth: 4, label: it.name, kind: it.kind, fqn, expandable: false });
        }
      }
    }
    const catalogMatches = !objectFilters && query !== "" && has(c.name);
    if (active && catalogBlock.length === 0 && !catalogMatches) continue;
    out.push({ key: `c:${c.name}`, depth: 1, label: c.name, kind: "CATALOG", fqn: c.name, expandable: true });
    if (open(`c:${c.name}`)) out.push(...catalogBlock);
  }
  return out;
}

function rowKeyOf(sel: string[], tree: Tree | undefined): string {
  const [c, s, n] = sel;
  if (n) {
    const kind = tree?.catalogs.find((x) => x.name === c)?.schemas.find((x) => x.name === s);
    return kind ? `o:${c}.${s}.${n}` : "";
  }
  return s ? `s:${c}.${s}` : c ? `c:${c}` : "";
}

function ForYou({ selected }: { selected: string }) {
  const router = useRouter();
  const favorites = useAsyncItems("/favorites");
  const recents = useAsyncItems("/recents");
  const section = (title: string, icon: React.ReactNode, q: { items: Item[] | null; error: string | null }) => (
    <div className="mb-3">
      <div className="flex h-7 items-center gap-1.5 px-2 text-[12px] font-semibold text-[var(--muted)]">{icon}{title}</div>
      {q.error ? <div className="px-2 py-1 text-[var(--err)]">{q.error}</div> : !q.items ? <div className="px-2 py-2"><Spinner size={14} /></div>
        : q.items.length === 0 ? <div className="px-2 py-1 text-[var(--muted)]">{title === "Favorites" ? "No favorites yet" : "Nothing opened yet"}</div>
        : q.items.map((i) => (
          <button key={i.fqn} type="button" onClick={() => router.push(pathFor(i.fqn))}
            className={cx("flex h-7 w-full items-center gap-2 rounded px-2 text-left hover:bg-[var(--hover)]", pathFor(i.fqn) === selected && "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]")}>
            <KindIcon kind={i.kind} className="shrink-0" />
            <span className="min-w-0 flex-1 truncate">{i.name}</span>
            <span className="truncate text-[12px] text-[var(--muted)]">{i.kind === "CATALOG" ? "" : i.kind === "SCHEMA" ? i.catalog : `${i.catalog}.${i.schema}`}</span>
          </button>
        ))}
    </div>
  );
  return <div className="min-h-0 flex-1 overflow-auto px-2 pb-3">{section("Favorites", <Star size={14} />, favorites)}{section("Recents", <Clock size={14} />, recents)}</div>;
}

function useAsyncItems(path: string) {
  const [state, setState] = useState<{ items: Item[] | null; error: string | null }>({ items: null, error: null });
  useEffect(() => {
    let live = true;
    cat<Item[]>(path).then((items) => live && setState({ items, error: null }), (e: Error) => live && setState({ items: null, error: e.message }));
    return () => { live = false; };
  }, [path]);
  return state;
}

function check(on: boolean) {
  return on ? <Check /> : <span className="size-4" />;
}

export default function CatalogTree({ tree, loading, error, selected, onRefresh, onCreate, engines, engine, onEngine, showSystem, onShowSystem }: {
  tree: Tree | undefined; loading: boolean; error: string | undefined; selected: string[]; onRefresh: () => void;
  onCreate: (kind: CreateKind) => void;
  engines: { name: string; label?: string; status: string; version: string | null }[]; engine: string; onEngine: (name: string) => void;
  showSystem: boolean; onShowSystem: (v: boolean) => void;
}) {
  const router = useRouter();
  const canChange = useCanChange();
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<"catalog" | "foryou">("catalog");
  const [filters, setFilters] = useState<Filters>({ types: new Set(), tags: new Set(), owners: new Set() });
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [focusKey, setFocusKey] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const [cat0, sch, name] = selected;
  const selectedKey = rowKeyOf(selected, tree);
  // Ancestors of the current selection stay open until the user collapses them.
  const ancestors = useMemo(() => {
    const a = new Set<string>(["org"]);
    if (cat0) a.add(`c:${cat0}`);
    if (sch) a.add(`s:${cat0}.${sch}`);
    if (name) for (const g of ["tables", "volumes", "functions"]) a.add(`g:${cat0}.${sch}:${g}`);
    return a;
  }, [cat0, sch, name]);
  const isOpen = (key: string) => open[key] ?? ancestors.has(key);
  const rows = useMemo(() => (tree ? buildRows(tree, query, filters, isOpen) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [tree, query, filters, open, ancestors]);
  const toggle = (key: string) => setOpen((o) => ({ ...o, [key]: !isOpen(key) }));
  const filtering = query.trim() !== "" || filters.types.size + filters.tags.size + filters.owners.size > 0;

  useEffect(() => {
    if (!selectedKey) return;
    listRef.current?.querySelector(`[data-key="${CSS.escape(selectedKey)}"]`)?.scrollIntoView({ block: "nearest" });
  }, [selectedKey, rows.length]);

  const owners = useMemo(() => {
    const s = new Set<string>();
    tree?.catalogs.forEach((c) => c.schemas.forEach((x) => { s.add(x.owner); x.tables.forEach((t) => s.add(t.owner)); x.volumes.forEach((t) => s.add(t.owner)); x.functions.forEach((t) => s.add(t.owner)); }));
    return [...s].sort();
  }, [tree]);

  const flip = (k: keyof Filters, v: string) => setFilters((f) => {
    const next = new Set(f[k]);
    if (!next.delete(v)) next.add(v);
    return { ...f, [k]: next };
  });
  const filterItems: MenuEntry[] = [
    { label: "Type", items: TYPES.map(([id, label]) => ({ label, icon: check(filters.types.has(id)), onSelect: () => flip("types", id) })) },
    { label: "Tag", items: tree?.tag_keys.length ? tree.tag_keys.map((k) => ({ label: k, icon: check(filters.tags.has(k)), onSelect: () => flip("tags", k) })) : [{ label: "No tags in use", disabled: true }] },
    { label: "Owners", items: owners.map((o) => ({ label: o, icon: check(filters.owners.has(o)), onSelect: () => flip("owners", o) })) },
    { type: "separator" },
    { label: "Clear filters", disabled: filters.types.size + filters.tags.size + filters.owners.size === 0, onSelect: () => setFilters({ types: new Set(), tags: new Set(), owners: new Set() }) },
  ];

  const current = engines.find((e) => e.name === engine);
  const tone = current?.status === "ready" ? "ok" : current?.status === "stopped" ? "warn" : current ? "err" : "neutral";

  const keys = (e: KeyboardEvent) => {
    const i = Math.max(0, rows.findIndex((r) => r.key === (focusKey ?? selectedKey)));
    const r = rows[i];
    if (!r) return;
    const go = (idx: number) => {
      const t = rows[Math.max(0, Math.min(rows.length - 1, idx))];
      setFocusKey(t.key);
      listRef.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(t.key)}"]`)?.focus();
    };
    if (e.key === "ArrowDown") { e.preventDefault(); go(i + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); go(i - 1); }
    else if (e.key === "Home") { e.preventDefault(); go(0); }
    else if (e.key === "End") { e.preventDefault(); go(rows.length - 1); }
    else if (e.key === "ArrowRight") {
      e.preventDefault();
      if (r.expandable && !isOpen(r.key) && !filtering) toggle(r.key);
      else if (rows[i + 1] && rows[i + 1].depth > r.depth) go(i + 1);
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      if (r.expandable && isOpen(r.key) && !filtering) toggle(r.key);
      else for (let j = i - 1; j >= 0; j--) if (rows[j].depth < r.depth) { go(j); break; }
    } else if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      if (r.fqn) router.push(pathFor(r.fqn));
      else if (r.expandable && !filtering) toggle(r.key);
    }
  };

  const rowMenu = (r: Row): MenuEntry[] => [
    { label: "Open", onSelect: () => r.fqn && router.push(pathFor(r.fqn)) },
    { label: "Copy full name", icon: <Copy />, onSelect: () => void copyText(r.fqn ?? r.label, "Name") },
  ];

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="px-2 pt-[11px]">
        <div className="flex h-6 items-center pl-1">
          <span className="text-[13px] font-semibold tracking-tight">Catalog</span>
          <div className="ml-auto flex items-center gap-1">
            <Menu align="end" trigger={<IconButton size="sm" label="Settings" icon={<Settings />} />} items={[
              { label: showSystem ? "Hide system schemas" : "Show system schemas", icon: check(showSystem), onSelect: () => onShowSystem(!showSystem) },
              { label: "Manage engines", href: "/engines" },
              { label: "Unity Catalog server", href: "/catalog/uc" },
              { label: "Delta Sharing", href: "/catalog/sharing" },
            ]} />
            <IconButton size="sm" label="Refresh" icon={<RefreshCw />} onClick={onRefresh} />
            <Menu align="end" disabled={!canChange} trigger={<IconButton size="sm" label={canChange ? "Add" : READ_ONLY_REASON} icon={<Plus />} disabled={!canChange} />} items={[
              { label: "Add data", href: "/ingestion" },
              { label: "Upload to volume", onSelect: () => onCreate("upload") },
              { type: "separator" },
              ...(tree?.can_create_catalog ? [{ label: "Create a catalog", onSelect: () => onCreate("catalog") }] : []),
              { label: "Create a schema", onSelect: () => onCreate("schema") },
              { label: "Create a table", onSelect: () => onCreate("table") },
              ...(tree?.engine === "duckdb" ? [{ label: "Create a Delta table", onSelect: () => onCreate("delta") }] : []),
              { label: "Create a volume", onSelect: () => onCreate("volume") },
            ]} />
          </div>
        </div>
        <Menu triggerClassName="mt-2 flex w-full" width={280} trigger={
          <button type="button" aria-label="Engine" className="flex h-8 w-full items-center gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-1)] px-2 text-left hover:border-[var(--control-border)] hover:bg-[var(--hover)]">
            <StatusDot tone={tone} title={current?.status ?? ""} />
            <span className="min-w-0 flex-1 truncate">{current?.label ?? engine}</span>
            {current && <Badge tone={tone} className="shrink-0">{current.status === "ready" ? "Ready" : current.status}</Badge>}
            {current?.version && <span className="shrink-0 text-[12px] text-[var(--muted)]">{current.version}</span>}
          </button>
        } items={engines.map((e) => ({ label: e.label ?? e.name, icon: check(e.name === engine), description: e.status === "ready" ? `Ready${e.version ? `, ${e.version}` : ""}` : e.status, onSelect: () => onEngine(e.name) }))} />
        <div className="mt-3 flex h-6 items-center justify-between">
          <Menu triggerClassName="flex" trigger={
            <button type="button" aria-label="Switch view" className="flex h-6 items-center gap-1.5 rounded px-1 hover:bg-[var(--hover)]">
              {mode === "catalog" ? <KindIcon kind="CATALOG" className="text-[var(--muted)]" /> : <User size={16} className="text-[var(--muted)]" />}
              <span>{mode === "catalog" ? "Catalog" : "For you"}</span>
              <ChevronDown size={14} className="text-[var(--muted)]" />
            </button>
          } items={[
            { label: "Catalog", icon: <KindIcon kind="CATALOG" />, onSelect: () => setMode("catalog") },
            { label: "For you", icon: <User />, onSelect: () => setMode("foryou") },
          ]} />
          {mode === "catalog" && <IconButton size="sm" label="Collapse all" icon={<FoldVertical />} onClick={() => setOpen(Object.fromEntries([...(tree?.catalogs.flatMap((c) => [`c:${c.name}`, ...c.schemas.map((s) => `s:${c.name}.${s.name}`)]) ?? []), "org"].map((k) => [k, k === "org"])))} />}
        </div>
        {mode === "catalog" && (
          <div className="mt-3 flex h-8 overflow-hidden rounded border border-[var(--control-border)] bg-[var(--surface-2)] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)]">
            <Input aria-label="Search catalog" placeholder="Type to search" value={query} onChange={(e) => setQuery(e.target.value)} wrapperClassName="min-w-0 flex-1 rounded-none border-0 hover:border-0" />
            <Menu align="end" triggerClassName="border-l border-[var(--control-border)]" trigger={
              <button type="button" aria-label="Filter options" className={cx("flex h-full w-[42px] items-center justify-center hover:bg-[var(--hover)]", filters.types.size + filters.tags.size + filters.owners.size > 0 ? "text-[var(--accent-text)]" : "text-[var(--muted)]")}><Filter size={16} /></button>
            } items={filterItems} />
          </div>
        )}
      </div>
      {mode === "foryou" ? <ForYou selected={pathFor(selected.join("."))} /> : (
        <div ref={listRef} role="tree" aria-label="Catalog" className="mt-2 min-h-0 flex-1 overflow-auto px-2 pb-3" onKeyDown={keys}>
          {error && <div className="px-2 py-2 text-[var(--err)]">{error}{engine === "uc" && <> <Link href="/catalog/uc" className="underline">Open the Unity Catalog server page</Link></>}</div>}
          {!tree && loading && <div className="flex px-2 py-3"><Spinner size={16} /></div>}
          {tree && filtering && rows.length <= 1 && <div className="px-2 py-6 text-center text-[var(--muted)]">No matches</div>}
          {tree && !filtering && tree.catalogs.length === 0 && <div className="px-2 py-6 text-center text-[var(--muted)]">This engine has no catalogs</div>}
          {rows.map((r) => {
            const sel = r.key === selectedKey;
            const expanded = filtering || isOpen(r.key);
            const tabbable = (focusKey ?? selectedKey ?? "org") === r.key || (!focusKey && !selectedKey && r.key === "org");
            return (
              <div key={r.key} data-key={r.key} role="treeitem" aria-selected={sel} aria-level={r.depth + 1} aria-expanded={r.expandable ? expanded : undefined}
                tabIndex={tabbable ? 0 : -1} onFocus={() => setFocusKey(r.key)}
                onClick={() => { if (r.fqn) router.push(pathFor(r.fqn)); if (r.expandable && !filtering && (!r.fqn || !isOpen(r.key))) toggle(r.key); }}
                className={cx("group relative flex h-7 cursor-pointer items-center gap-1 rounded pr-1 outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus)]",
                  sel ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)]")}
                style={{ paddingLeft: 8 + r.depth * 12 }}>
                {Array.from({ length: r.depth }, (_, k) => <span key={k} aria-hidden className="pointer-events-none absolute inset-y-0 w-px bg-[var(--divider)]" style={{ left: 16 + k * 12 }} />)}
                {r.expandable ? (
                  <button type="button" tabIndex={-1} aria-label={expanded ? "Collapse" : "Expand"} className="flex size-4 shrink-0 items-center justify-center text-[var(--muted)]"
                    onClick={(e) => { e.stopPropagation(); if (!filtering) toggle(r.key); }}>
                    {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                  </button>
                ) : r.kind === "GROUP" ? <span className="size-4 shrink-0" /> : null}
                {r.kind !== "ORG" && r.kind !== "GROUP" && <KindIcon kind={r.kind} className="shrink-0" />}
                <span className={cx("min-w-0 flex-1 truncate", r.kind === "GROUP" && "text-[12px] text-[var(--muted)]")} title={r.label}>{r.label}</span>
                {r.fqn && (
                  <span className="opacity-0 focus-within:opacity-100 group-hover:opacity-100" onClick={(e) => e.stopPropagation()}>
                    <Menu align="end" trigger={<IconButton size="sm" label={`Actions for ${r.label}`} icon={<MoreVertical />} tooltip={false} />} items={rowMenu(r)} />
                  </span>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
