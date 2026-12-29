// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { BadgeCheck, Ban, Box, ChevronDown, ChevronUp, ListFilter, MoreHorizontal, Plus, SlidersHorizontal, User, X } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { Badge, Button, Chip, EmptyState, IconButton, IconTile, Input, Menu, Page, PageHeader, SearchInput, Select, Skeleton, Table, Tabs, cx, toast, type Column } from "@/components/shell";
import { ColumnChooser, ConfirmDialog, ErrorBox, Pager, Popover, useCanRunModels, useFetch } from "../ui";
import { FeedbackLink } from "../FeedbackLink";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { CreateModelDialog } from "./dialogs";
import { AliasChip, Location, TagChip, ago, modelHref, modelPath, serveHref, useCatalogLocations, type Model, type ModelList } from "./shared";

const PAGE_SIZE = 25;
type Registry = "uc" | "workspace";
type Sort = "relevance" | "name" | "modified";
type View = "list" | "detail";
type Status = "certified" | "deprecated";

const UC_COLUMNS = [
  { id: "location", label: "Location" }, { id: "modified", label: "Modified" }, { id: "owner", label: "Owner" }, { id: "tags", label: "Tags" },
  { id: "latest", label: "Latest version" }, { id: "aliases", label: "Aliases" }, { id: "served", label: "Serving" },
];
const WS_COLUMNS = [
  { id: "latest", label: "Latest version" }, { id: "staging", label: "Staging" }, { id: "production", label: "Production" },
  { id: "modified", label: "Modified" }, { id: "owner", label: "Created by" }, { id: "tags", label: "Tags" },
];
const UC_DEFAULT = ["location", "modified", "owner", "tags"];
const WS_DEFAULT = WS_COLUMNS.map((c) => c.id);

type Filters = { owner: string; location: string | null; status: Status[]; tag: string | null; domains: string[]; mine: boolean; certified: boolean };
const NO_FILTERS: Filters = { owner: "", location: null, status: [], tag: null, domains: [], mine: false, certified: false };

const lower = (s: string | null | undefined) => (s ?? "").toLowerCase();
const plain = (md: string) => md.replace(/[#*_`>[\]()]/g, "").replace(/\s+/g, " ").trim();

function relevance(m: Model, q: string): number {
  const n = lower(m.name);
  if (n === q) return 0;
  if (lower(m.short_name).startsWith(q) || n.startsWith(q)) return 1;
  if (n.includes(q)) return 2;
  return 3;
}

function TagsCell({ tags }: { tags: Record<string, string> }) {
  const entries = Object.entries(tags);
  if (entries.length === 0) return <span className="text-[var(--muted)]">-</span>;
  const [k, v] = entries[0];
  return (
    <span className="inline-flex items-center gap-1" title={entries.map(([a, b]) => `${a}: ${b}`).join("\n")}>
      <TagChip k={k} v={v} max={150} />
      {entries.length > 1 && <Badge>+{entries.length - 1}</Badge>}
    </span>
  );
}

function CertIcon({ status }: { status: Model["certification"] }) {
  if (status === "certified") return <span title="Certified" className="shrink-0 text-[var(--accent-4)]"><BadgeCheck size={14} /></span>;
  if (status === "deprecated") return <span title="Deprecated" className="shrink-0 text-[var(--accent-5)]"><Ban size={14} /></span>;
  return null;
}

function FilterSection({ title, children, action }: { title: ReactNode; children: ReactNode; action?: ReactNode }) {
  const [open, setOpen] = useState(true);
  return (
    <section className="border-b border-[var(--divider)] py-3 first:pt-0 last:border-b-0 last:pb-0">
      <div className="flex items-center justify-between">
        <h3 className="text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">{title}</h3>
        <span className="flex items-center gap-2">
          {action}
          <IconButton label={open ? "Collapse" : "Expand"} icon={open ? <ChevronUp /> : <ChevronDown />} size="sm" tooltip={false} onClick={() => setOpen(!open)} />
        </span>
      </div>
      {open && <div className="mt-2">{children}</div>}
    </section>
  );
}

function CheckRow({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode }) {
  return (
    <label className="flex cursor-pointer items-center gap-2 py-1">
      <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={checked} onChange={(e) => onChange(e.target.checked)} />{children}
    </label>
  );
}

export function ModelsList() {
  const router = useRouter();
  const canChange = useCanChange(); // creating, serving, sharing and deleting a model are refused (403) to a read-only role
  const canRun = useCanRunModels(); // serving a model runs its code on the server: refused (403) without code.execute
  const params = useSearchParams();
  const explicit = params.get("tab");
  // The New menu opens this page with ?create=1. The dialog follows the URL (the page is kept alive between visits, so state set only at first render would never open it again).
  const urlCreate = params.get("create") === "1";
  const [opened, setCreating] = useState(false);
  const creating = opened || urlCreate;
  const [text, setText] = useState("");
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [panel, setPanel] = useState(false);
  const [sort, setSort] = useState<Sort>("modified");
  const [view, setView] = useState<View>("list");
  const [ucCols, setUcCols] = useState(UC_DEFAULT);
  const [wsCols, setWsCols] = useState(WS_DEFAULT);
  const [page, setPage] = useState(0);
  const [toDelete, setToDelete] = useState<Model | null>(null);
  const [permsFor, setPermsFor] = useState<string | null>(null);
  const models = useFetch<ModelList>("/api/models", 15000);
  const known = useCatalogLocations();

  const all = models.data?.items;
  const me = models.data?.me;
  const ucAll = useMemo(() => (all ?? []).filter((m) => m.catalog), [all]);
  const wsAll = useMemo(() => (all ?? []).filter((m) => !m.catalog), [all]);
  const registry: Registry = explicit === "workspace" ? "workspace" : explicit === "uc" ? "uc" : ucAll.length === 0 && wsAll.length > 0 ? "workspace" : "uc";
  const pool = registry === "uc" ? ucAll : wsAll;

  const domains = useMemo(() => [...new Set(pool.map((m) => m.tags.domain).filter(Boolean))].sort(), [pool]);
  const locations = useMemo(() => [...new Set(pool.map((m) => m.location).filter((l): l is string => !!l))].sort(), [pool]);
  const tagOptions = useMemo(() => [...new Set(pool.flatMap((m) => Object.entries(m.tags).map(([k, v]) => `${k}:${v}`)))].sort(), [pool]);

  const rows = useMemo(() => {
    const q = text.trim().toLowerCase();
    const f = filters;
    let out = pool.filter((m) => {
      const mine = !!me && (m.owner === me.username);
      if (q && !(lower(m.name).includes(q) || lower(m.description).includes(q) || Object.entries(m.tags).some(([k, v]) => lower(`${k}:${v}`).includes(q)))) return false;
      if (f.mine && !mine) return false;
      if (f.certified && m.certification !== "certified") return false;
      if (f.owner && !lower(m.owner_name).includes(lower(f.owner)) && !lower(m.owner).includes(lower(f.owner))) return false;
      if (f.location && m.location !== f.location) return false;
      if (f.status.length && !(m.certification && f.status.includes(m.certification))) return false;
      if (f.tag && !Object.entries(m.tags).some(([k, v]) => `${k}:${v}` === f.tag)) return false;
      if (f.domains.length && !f.domains.includes(m.tags.domain)) return false;
      return true;
    });
    out = [...out].sort((a, b) => {
      if (sort === "name") return a.name.localeCompare(b.name);
      if (sort === "relevance" && q) return relevance(a, q) - relevance(b, q) || b.last_updated_time - a.last_updated_time;
      return b.last_updated_time - a.last_updated_time;
    });
    return out;
  }, [pool, text, filters, sort, me]);

  const pageRows = rows.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
  const panelCount = (filters.owner ? 1 : 0) + (filters.location ? 1 : 0) + (filters.status.length ? 1 : 0) + (filters.tag ? 1 : 0);
  const anyFilter = panelCount > 0 || filters.mine || filters.certified || filters.domains.length > 0 || text.trim() !== "";
  const set = (patch: Partial<Filters>) => { setFilters((f) => ({ ...f, ...patch })); setPage(0); };
  const reset = () => { setFilters(NO_FILTERS); setText(""); setPage(0); };
  const cols = registry === "uc" ? ucCols : wsCols;
  const noun = registry === "uc" ? "Unity Catalog" : "workspace registry";
  const showPanel = panel && registry === "uc";

  const switchTab = (t: Registry) => { setFilters(NO_FILTERS); setText(""); setPage(0); router.replace(t === "uc" ? "/models?tab=uc" : "/models?tab=workspace"); };

  function cell(m: Model, id: string): ReactNode {
    switch (id) {
      case "location": return <Location model={m} known={known} />;
      case "modified": return <span title={new Date(m.last_updated_time).toLocaleString()}>{ago(m.last_updated_time)}</span>;
      case "owner": return m.owner_name ? <span className="inline-flex items-center gap-2"><User size={14} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{m.owner_name}</span></span> : "-";
      case "tags": return <TagsCell tags={m.tags} />;
      case "latest": return m.latest_version ? `Version ${m.latest_version}` : "-";
      case "aliases": return Object.keys(m.aliases).length
        ? <span className="inline-flex items-center gap-1">{Object.entries(m.aliases).slice(0, 2).map(([a, v]) => <AliasChip key={a} alias={a} version={v} />)}{Object.keys(m.aliases).length > 2 && <Badge>+{Object.keys(m.aliases).length - 2}</Badge>}</span>
        : "-";
      case "served": return m.served ? <Link href="/serving" onClick={(e) => e.stopPropagation()}><Badge tone="ok" dot>Served</Badge></Link> : "-";
      case "staging": return m.stages.Staging ? <Badge tone="warn">Version {m.stages.Staging}</Badge> : "-";
      case "production": return m.stages.Production ? <Badge tone="ok">Version {m.stages.Production}</Badge> : "-";
      default: return null;
    }
  }
  const heading = (id: string) => (registry === "uc" ? UC_COLUMNS : WS_COLUMNS).find((c) => c.id === id)?.label ?? id;

  const rowMenu = (m: Model) => (
    <Menu align="end" trigger={<IconButton label={`Actions for ${m.name}`} icon={<MoreHorizontal />} size="sm" tooltip={false} />} items={[
      { label: "Open", href: modelHref(m.name) },
      ...(canChange ? [
        { label: "Serve this model", href: serveHref(m.name, m.latest_version ? { version: m.latest_version } : {}), disabled: !m.latest_version || !canRun, description: canRun ? undefined : "Needs code.execute" },
        { label: "Permissions", onSelect: () => setPermsFor(m.name) },
        { type: "separator" as const },
        { label: "Delete", danger: true, onSelect: () => setToDelete(m) },
      ] : []),
    ]} />
  );

  const columns: Column<Model>[] = [
    {
      key: "name", header: "Name", width: registry === "uc" ? "26%" : "22%",
      cell: (m) => (
        <Link href={modelHref(m.name)} onClick={(e) => e.stopPropagation()} title={m.name} className="flex min-w-0 items-center gap-2.5 hover:underline">
          <IconTile icon={<Box />} hue="violet" size="sm" />
          <span className="truncate font-medium">{registry === "uc" ? m.short_name : m.name}</span>
          <CertIcon status={m.certification} />
        </Link>
      ),
    },
    ...cols.map((id): Column<Model> => ({ key: id, header: heading(id), cell: (m) => cell(m, id) })),
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right", cell: (m) => <span onClick={(e) => e.stopPropagation()}>{rowMenu(m)}</span> },
  ];

  const emptyArt = anyFilter ? "search" : "data";
  const empty = all ? (
    <EmptyStateBlock art={emptyArt} anyFilter={anyFilter} noun={noun} registry={registry} canChange={canChange} onReset={reset} onCreate={() => setCreating(true)} />
  ) : null;

  return (
    <Page>
      <PageHeader title="Registered models" icon={<Box />} iconHue="violet"
        description={<>Version, govern and serve machine learning models. <Link href="/learn" className="text-[var(--link)] hover:underline">Learn more</Link> <span className="ml-3 text-[13px]"><FeedbackLink area="Registered models" /></span></>}
        actions={<Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => setCreating(true)}>Create model</Button>}
        tabs={<Tabs value={registry} onChange={switchTab} tabs={[
          { value: "uc", label: "Unity Catalog", count: all ? ucAll.length : undefined }, { value: "workspace", label: "Workspace Model Registry", count: all ? wsAll.length : undefined }]} />} />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <SearchInput value={text} onValueChange={(v) => { setText(v); setPage(0); }} placeholder={`Search ${noun} models`} aria-label={`Search ${noun} models`} wrapperClassName="w-[340px] max-w-full" />
        {registry === "uc" && (
          <>
            <Chip selected={panel || panelCount > 0} onClick={() => setPanel(!panel)} icon={<SlidersHorizontal />}>Filters{panelCount > 0 && <span className="rounded-full bg-[var(--accent)] px-1.5 text-[11px] text-[var(--accent-fg)]">{panelCount}</span>}</Chip>
            <Popover label="Domain" width={240} className="[&>button]:rounded-full [&>button]:pl-3 [&>button]:pr-2">
              {() => (
                <div className="max-h-[260px] overflow-auto px-3 py-1">
                  {domains.length === 0 && <div className="py-1 text-[var(--muted)]">No domains yet</div>}
                  {domains.map((d) => (
                    <CheckRow key={d} checked={filters.domains.includes(d)} onChange={(on) => set({ domains: on ? [...filters.domains, d] : filters.domains.filter((x) => x !== d) })}>{d}</CheckRow>
                  ))}
                </div>
              )}
            </Popover>
          </>
        )}
        <Chip selected={filters.mine} onClick={() => set({ mine: !filters.mine })}>Owned by me{filters.mine && <X size={14} />}</Chip>
        {registry === "uc" && <Chip selected={filters.certified} icon={<BadgeCheck className="text-[var(--accent-4)]" />} onClick={() => set({ certified: !filters.certified })}>Certified{filters.certified && <X size={14} />}</Chip>}
        {anyFilter && <Button variant="link" onClick={reset}>Reset filters</Button>}
        <div className="ml-auto flex items-center gap-2">
          <Select<Sort> value={sort} onChange={setSort} prefix={<ListFilter size={14} className="text-[var(--muted)]" />} className="w-[160px]" aria-label="Sort models"
            options={[{ value: "relevance", label: "Relevance" }, { value: "name", label: "Name" }, { value: "modified", label: "Modified" }]} />
          {registry === "uc" && (
            <Select<View> value={view} onChange={setView} className="w-[110px]" aria-label="View" options={[{ value: "list", label: "List" }, { value: "detail", label: "Detail" }]} />
          )}
          {!(view === "detail" && registry === "uc") && <ColumnChooser columns={registry === "uc" ? UC_COLUMNS : WS_COLUMNS} visible={cols} onChange={(v) => (registry === "uc" ? setUcCols : setWsCols)(v)} />}
        </div>
      </div>

      <div className={cx(showPanel && "grid grid-cols-[272px_minmax(0,1fr)] items-start gap-x-5")}>
        {showPanel && (
          <aside aria-label="Filters" className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <FilterSection title={filters.owner ? "Owner (1)" : "Owner"} action={filters.owner ? <Button variant="link" onClick={() => set({ owner: "" })}>Clear</Button> : null}>
              <Input aria-label="Search users" placeholder="Search users" value={filters.owner} onChange={(e) => set({ owner: e.target.value })} wrapperClassName="w-full" />
            </FilterSection>
            <FilterSection title="Location">
              <Select value={filters.location} onChange={(v) => set({ location: v || null })} placeholder="Any location" className="w-full" aria-label="Location" options={[{ value: "", label: "Any location" }, ...locations.map((l) => ({ value: l, label: l }))]} />
            </FilterSection>
            <FilterSection title="Status">
              <CheckRow checked={filters.status.includes("certified")} onChange={(on) => set({ status: on ? [...filters.status, "certified"] : filters.status.filter((s) => s !== "certified") })}><BadgeCheck size={16} className="text-[var(--accent-4)]" />Certified</CheckRow>
              <CheckRow checked={filters.status.includes("deprecated")} onChange={(on) => set({ status: on ? [...filters.status, "deprecated"] : filters.status.filter((s) => s !== "deprecated") })}><Ban size={16} className="text-[var(--accent-5)]" />Deprecated</CheckRow>
            </FilterSection>
            <FilterSection title="Tags">
              <Select value={filters.tag} onChange={(v) => set({ tag: v || null })} placeholder="Any tag" className="w-full" aria-label="Tag" options={[{ value: "", label: "Any tag" }, ...tagOptions.map((t) => ({ value: t, label: t }))]} />
            </FilterSection>
            <FilterSection title="Domains">
              {domains.length === 0 ? <div className="text-[var(--muted)]">No domains. Tag a model with domain:name to create one.</div> : domains.map((d) => (
                <CheckRow key={d} checked={filters.domains.includes(d)} onChange={(on) => set({ domains: on ? [...filters.domains, d] : filters.domains.filter((x) => x !== d) })}>{d}</CheckRow>
              ))}
            </FilterSection>
          </aside>
        )}

        <div className="min-w-0">
          {models.error && <div className="mb-3"><ErrorBox>{models.error}</ErrorBox></div>}

          {view === "detail" && registry === "uc" ? (
            <div className="space-y-3">
              {pageRows.map((m) => (
                <div key={m.name} className="rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4 transition-colors hover:border-[var(--line-strong)] hover:bg-[var(--hover)]">
                  <Link href={modelHref(m.name)} className="flex items-center gap-2.5 font-semibold hover:underline"><IconTile icon={<Box />} hue="violet" size="sm" />{m.short_name}<CertIcon status={m.certification} /></Link>
                  <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[var(--muted)]"><Location model={m} known={known} /><span>Modified {ago(m.last_updated_time)}</span>{m.owner_name && <span>Owner {m.owner_name}</span>}</div>
                  {m.description && <p className="mt-2 line-clamp-2 break-words">{plain(m.description)}</p>}
                  {Object.keys(m.tags).length > 0 && <div className="mt-2 flex flex-wrap gap-2">{Object.entries(m.tags).slice(0, 6).map(([k, v]) => <TagChip key={k} k={k} v={v} />)}</div>}
                </div>
              ))}
              {!all && !models.error && <Skeleton className="h-28 w-full" />}
              {empty}
            </div>
          ) : (
            <Table columns={columns} rows={pageRows} rowKey={(m) => m.name} onRowClick={(m) => router.push(modelHref(m.name))} loading={!all && !models.error} empty={empty} />
          )}

          {(page > 0 || rows.length > PAGE_SIZE) && <Pager page={page} hasNext={(page + 1) * PAGE_SIZE < rows.length} onPage={setPage} />}
        </div>
      </div>

      {creating && <CreateModelDialog onClose={() => { setCreating(false); if (urlCreate) router.replace(explicit ? `/models?tab=${encodeURIComponent(explicit)}` : "/models"); }} onCreated={(m) => router.push(modelHref(m.name))} />}
      {permsFor && <ObjectAccessDialog open kind="registered-model" objectId={permsFor} title={permsFor} onClose={() => setPermsFor(null)} />}
      {toDelete && (
        <ConfirmDialog title="Delete model?" confirmLabel="Delete"
          message={<>This permanently deletes <b className="text-[var(--text)]">{toDelete.name}</b> and all {toDelete.version_count} of its versions.</>}
          onCancel={() => setToDelete(null)}
          onConfirm={async () => { await api(modelPath(toDelete.name), { method: "DELETE" }); toast.success("Model deleted"); setToDelete(null); models.reload(); }} />
      )}
    </Page>
  );
}

function EmptyStateBlock({ art, anyFilter, noun, registry, canChange, onReset, onCreate }: { art: "search" | "data"; anyFilter: boolean; noun: string; registry: Registry; canChange: boolean; onReset: () => void; onCreate: () => void }) {
  return (
    <EmptyState art={art}
      title={anyFilter ? "No models match your filters" : `No ${noun} models yet`}
      description={anyFilter ? "Try a different search or clear the filters."
        : registry === "uc" ? "Register a model from an experiment run with a three-level name such as workspace.default.churn, or create an empty model."
          : "Register a model from an experiment run with a plain name, or create an empty model."}
      action={anyFilter ? <Button onClick={onReset}>Reset filters</Button> : <div className="flex gap-2"><Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={onCreate}>Create model</Button><Button href="/experiments">Go to experiments</Button></div>} />
  );
}
