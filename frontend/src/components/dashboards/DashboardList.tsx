// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ownerLabel } from "@/components/workspace/privacy";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, useTransition } from "react";
import { BadgeCheck, ChevronDown, Columns3, Copy, Flame, LayoutGrid, LayoutList, LayoutDashboard, MoreVertical, Pencil, Plus, SlidersHorizontal, Star, Trash2, Upload, User } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import {
  Badge, Button, Chip, Dialog, EmptyArt, EmptyState, IconButton, IconTile, Input, Menu, Page, PageHeader, Popover, SearchInput, Select, Table, buttonClass, cx, toast,
  type Column, type Hue, type MenuEntry,
} from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { errorMessage, localStamp, timeAgo } from "@/components/workspace/ui";
import { emptyDefinition, normalizeDefinition } from "./normalize";
import { TEMPLATES } from "./templates";
import { ImportDialog } from "./ImportDialog";
import type { DashboardSummary } from "./types";

const DAY = 86_400_000;
type Domain = { id: string; name: string };
/** `domain` holds a Discover domain name: that is what GET /api/dashboards filters on. */
type Filters = { owner: string; certified: boolean; deprecated: boolean; favorites: boolean; popular: boolean; mine: boolean; since: number | null; domain: string; tag: string };
const NONE: Filters = { owner: "", certified: false, deprecated: false, favorites: false, popular: false, mine: false, since: null, domain: "", tag: "" };
const SORTS = [{ value: "relevance", label: "Relevance" }, { value: "name", label: "Name" }, { value: "updated_at", label: "Last modified" }, { value: "created_at", label: "Created" }];
const COLUMNS = [{ key: "modified", label: "Modified" }, { key: "created", label: "Created" }, { key: "owner", label: "Owner" }, { key: "state", label: "Status" }, { key: "tags", label: "Tags" }] as const;
type ColKey = (typeof COLUMNS)[number]["key"];
const COLUMN_WIDTH: Record<ColKey, string> = { modified: "140px", created: "140px", owner: "140px", state: "130px", tags: "20%" };
const TEMPLATE_HUE: Record<string, Hue> = { sales: "cyan", mix: "violet", blank: "amber" };
const MAX_TAGS = 2;

function FilterSection({ title, children }: { title: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(true);
  return (
    <section className="border-b border-[var(--divider)] py-2 last:border-0">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex h-8 w-full cursor-pointer items-center text-left font-semibold">{title}<ChevronDown size={16} className={cx("ml-auto text-[var(--muted)] transition-transform", !open && "-rotate-90")} /></button>
      {open && <div className="pb-2 pt-1">{children}</div>}
    </section>
  );
}

function CheckLine({ checked, onChange, children }: { checked: boolean; onChange: () => void; children: React.ReactNode }) {
  return <label className="flex h-7 cursor-pointer items-center gap-2"><input type="checkbox" checked={checked} onChange={onChange} className="size-4" />{children}</label>;
}

function TagCell({ tags }: { tags: Record<string, string> }) {
  const entries = Object.entries(tags);
  if (entries.length === 0) return <span className="text-[var(--muted)]">-</span>;
  const text = (k: string, v: string) => (v ? `${k}: ${v}` : k);
  return (
    <span className="flex items-center gap-1 overflow-hidden" title={entries.map(([k, v]) => text(k, v)).join(", ")}>
      {entries.slice(0, MAX_TAGS).map(([k, v]) => <Badge key={k} className="min-w-0 max-w-[140px]"><span className="truncate">{text(k, v)}</span></Badge>)}
      {entries.length > MAX_TAGS && <span className="shrink-0 text-[12px] text-[var(--muted)]">+{entries.length - MAX_TAGS}</span>}
    </span>
  );
}

export default function DashboardList() {
  const router = useRouter();
  const canChange = useCanChange();
  const [items, setItems] = useState<DashboardSummary[] | null>(null);
  const [q, setQ] = useState("");
  const [f, setF] = useState<Filters>(NONE);
  const [panel, setPanel] = useState(false);
  const [sort, setSort] = useState("relevance");
  const [layout, setLayout] = useState<"list" | "grid">("list");
  const [cols, setCols] = useState<ColKey[]>(["modified", "owner", "state", "tags"]);
  const [domains, setDomains] = useState<Domain[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  // The page stays alive while another page shows, so a flag set on the way out would still be set when the person comes back: navigation progress is a transition, not state.
  const [navigating, startNavigation] = useTransition();
  const [deleting, setDeleting] = useState<DashboardSummary | null>(null);
  const [gallery, setGallery] = useState(false);
  const [domainOpen, setDomainOpen] = useState(false);
  const domainRef = useRef<HTMLSpanElement>(null);
  const colsRef = useRef<HTMLSpanElement>(null);
  const [colsOpen, setColsOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const [trashing, setTrashing] = useState(false);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    const qs = new URLSearchParams({ q, sort, order: sort === "name" ? "asc" : "desc" });
    if (f.mine) qs.set("owner", "me");
    else if (f.owner.trim()) qs.set("owner", f.owner.trim());
    if (f.certified) qs.set("certified", "true");
    if (f.deprecated) qs.set("deprecated", "true");
    if (f.favorites) qs.set("favorites", "true");
    if (f.popular) qs.set("popular", "true");
    if (f.since) qs.set("modified_since", String(Date.now() - f.since));
    if (f.domain) qs.set("domain", f.domain);
    try {
      const r = await api<{ dashboards: DashboardSummary[] }>(`/api/dashboards?${qs}`);
      if (mine === seq.current) { setItems(r.dashboards); setError(null); }
    } catch (e) {
      if (mine === seq.current) setError(errorMessage(e));
    }
  }, [q, f, sort]);

  useEffect(() => { const t = window.setTimeout(load, q ? 200 : 0); return () => window.clearTimeout(t); }, [load, q]);
  useEffect(() => { api<{ items: Domain[] }>("/api/discover/domains").then((r) => setDomains(r.items)).catch(() => setDomains([])); }, []);

  const act = async (fn: () => Promise<unknown>, done: string) => { try { await fn(); toast.success(done); await load(); } catch (e) { toast.error(e); } };
  const create = async (key: string, name: string, draft: unknown) => {
    if (busy || navigating) return;
    setBusy(key);
    try {
      const d = await api<DashboardSummary>("/api/dashboards", { method: "POST", body: JSON.stringify({ name, draft }) });
      startNavigation(() => router.push(`/dashboards/${d.id}`));
      toast.success("Dashboard created");
    } catch (e) { toast.error(e); } finally { setBusy(null); setGallery(false); }
  };
  const createBlank = () => create("new", `New Dashboard ${localStamp()}`, emptyDefinition());
  const trash = async (d: DashboardSummary) => {
    if (trashing) return;
    setTrashing(true);
    try {
      await api(`/api/dashboards/${d.id}`, { method: "DELETE" });
      setDeleting(null);
      toast.success(`Moved "${d.name}" to the Trash`, { action: { label: "Undo", onClick: () => { api(`/api/workspace/items/dashboard/${d.id}/restore`, { method: "POST" }).then(() => load()).catch((e) => toast.error(e)); } } });
      await load();
    } catch (e) { toast.error(e); } finally { setTrashing(false); }
  };

  const shown = useMemo(() => (items ?? []).filter((d) => !f.tag.trim() || Object.entries(d.tags).some(([k, v]) => `${k}${v ? `:${v}` : ""}`.toLowerCase().includes(f.tag.trim().toLowerCase()))), [items, f.tag]);
  const maxOpens = Math.max(1, ...shown.map((d) => d.open_count));
  const filtered = q.trim() !== "" || JSON.stringify(f) !== JSON.stringify(NONE);
  const toggle = (k: keyof Filters) => setF((s) => ({ ...s, [k]: !s[k] }));
  const daysChip = (ms: number) => setF((s) => ({ ...s, since: s.since === ms ? null : ms }));
  const open = (d: DashboardSummary) => router.push(`/dashboards/${d.id}`);
  const clearAll = () => { setF(NONE); setQ(""); };

  const rowMenu = (d: DashboardSummary): MenuEntry[] => [
    { label: "Open", icon: <Pencil />, onSelect: () => open(d) },
    { label: "View published", icon: <LayoutDashboard />, disabled: !d.published, onSelect: () => router.push(`/dashboards/${d.id}/published`) },
    { label: d.starred ? "Remove from favorites" : "Add to favorites", icon: <Star />, onSelect: () => act(() => api(`/api/dashboards/${d.id}`, { method: "PATCH", body: JSON.stringify({ starred: !d.starred }) }), d.starred ? "Removed from favorites" : "Added to favorites") },
    { label: "Clone", icon: <Copy />, onSelect: () => act(() => api(`/api/dashboards/${d.id}/duplicate`, { method: "POST" }), `Cloned "${d.name}"`) },
    ...(canChange && d.my_level === "CAN_MANAGE" ? [{ type: "separator" as const }, { label: "Move to trash", icon: <Trash2 />, danger: true, onSelect: () => setDeleting(d) }] : []),
  ];
  const actions = (d: DashboardSummary) => (
    <span className="inline-flex opacity-0 transition-opacity focus-within:opacity-100 group-hover/row:opacity-100" onClick={(e) => e.stopPropagation()}>
      <Menu align="end" trigger={<IconButton label={`Actions for ${d.name}`} icon={<MoreVertical />} size="sm" tooltip={false} />} items={rowMenu(d)} />
    </span>
  );

  const nameCell = (d: DashboardSummary) => (
    <span className="flex min-w-0 items-center gap-2.5">
      <IconTile icon={<LayoutDashboard />} hue="cyan" size="sm" />
      <Link href={`/dashboards/${d.id}`} onClick={(e) => e.stopPropagation()} className="truncate font-medium hover:text-[var(--accent-text)]" title={d.name}>{d.name}</Link>
      {d.certification === "certified" && <BadgeCheck size={14} className="shrink-0 text-[var(--accent-text)]" aria-label="Certified" />}
      {d.starred && <Star size={13} className="shrink-0 fill-[var(--warn)] text-[var(--warn)]" aria-label="Favorite" />}
      {d.open_count > 0 && (
        <span className="flex h-3 shrink-0 items-end gap-px" title={`Opened ${d.open_count} times`} aria-label={`Opened ${d.open_count} times`}>
          {[0.25, 0.5, 0.75, 1].map((t) => <span key={t} className={cx("w-[2px] rounded-[1px]", d.open_count / maxOpens >= t - 0.25 ? "bg-[var(--accent-3)]" : "bg-[var(--faint)]")} style={{ height: `${t * 100}%` }} />)}
        </span>
      )}
    </span>
  );
  const stateBadge = (d: DashboardSummary) => (d.certification === "deprecated" ? <Badge tone="warn" dot>Deprecated</Badge> : d.published ? <Badge tone="ok" dot>Published</Badge> : <Badge dot>Draft</Badge>);

  const columns: Column<DashboardSummary>[] = [
    { key: "name", header: "Name", cell: nameCell },
    ...COLUMNS.filter((c) => cols.includes(c.key)).map((c): Column<DashboardSummary> => ({
      key: c.key, header: c.label, width: COLUMN_WIDTH[c.key],
      cell: (d) => {
        switch (c.key) {
          case "modified": return <span title={new Date(d.updated_at).toLocaleString()}>{timeAgo(d.updated_at)}</span>;
          case "created": return <span title={new Date(d.created_at).toLocaleString()}>{timeAgo(d.created_at)}</span>;
          case "owner": return <span className="inline-flex items-center gap-1.5"><User size={14} className="text-[var(--muted)]" />{ownerLabel(d.owner)}</span>;
          case "state": return stateBadge(d);
          case "tags": return <TagCell tags={d.tags} />;
        }
      },
    })),
    {
      key: "actions", width: "72px", align: "right", header: (
        <span className="inline-flex">
          <span ref={colsRef} className="inline-flex"><IconButton label="Choose columns" icon={<Columns3 />} size="sm" onClick={() => setColsOpen((o) => !o)} /></span>
          <Popover anchorRef={colsRef} open={colsOpen} onClose={() => setColsOpen(false)} align="end" className="min-w-[180px] py-1">
            {COLUMNS.map((c) => (
              <label key={c.key} className="flex h-8 cursor-pointer items-center gap-2 px-3 font-normal hover:bg-[var(--hover)]">
                <input type="checkbox" checked={cols.includes(c.key)} onChange={() => setCols((s) => (s.includes(c.key) ? s.filter((k) => k !== c.key) : [...s, c.key]))} className="size-4" />{c.label}
              </label>
            ))}
          </Popover>
        </span>
      ),
      cell: actions,
    },
  ];

  const empty = filtered
    ? <EmptyState art="search" title="No dashboards match" description="Try a different keyword or adjust the filters." action={<Button onClick={clearAll}>Clear filters</Button>} />
    : (
      <EmptyState art="chart" title="No dashboards yet" description="Turn SQL results into charts, counters and tables, then publish a live view for your team."
        action={canChange ? <div className="flex gap-2"><Button variant="primary" icon={<Plus />} loading={busy === "new" || navigating} onClick={createBlank}>Create dashboard</Button><Button onClick={() => setGallery(true)}>Start from a sample</Button></div> : undefined} />
    );

  const domainLabel = f.domain || "Domain";

  return (
    <Page>
      <PageHeader title="Dashboards" icon={<LayoutDashboard />} iconHue="cyan"
        description="Build interactive views of your SQL results, publish them and keep them refreshed on a schedule."
        actions={<>
          <Button onClick={() => setGallery(true)} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}>View samples gallery</Button>
          <div className="flex">
            <Button variant="primary" icon={<Plus />} loading={busy === "new" || navigating} onClick={createBlank} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} className="rounded-r-none">Create dashboard</Button>
            <Menu align="end" disabled={!canChange} trigger={<button type="button" aria-label="More create options" disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} className={buttonClass("primary", "md", "w-8 rounded-l-none border-l-[color-mix(in_srgb,var(--on-grad)_30%,transparent)] px-0")}><ChevronDown size={16} /></button>}
              items={[{ label: "Create dashboard", icon: <Plus />, onSelect: createBlank }, { label: "Import dashboard from file", icon: <Upload />, onSelect: () => setImporting(true) }]} />
          </div>
          <Button href="/workspace?view=trash" icon={<Trash2 />}>Trash</Button>
        </>} />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={setQ} placeholder="Search dashboards" aria-label="Search dashboards" wrapperClassName="w-full sm:w-[320px]" />
        <Chip selected={panel} icon={<SlidersHorizontal />} onClick={() => setPanel((p) => !p)}>Filters</Chip>
        <span ref={domainRef} className="inline-flex">
          <Chip selected={!!f.domain} onClick={() => setDomainOpen((o) => !o)}>{domainLabel}<ChevronDown className="text-[var(--muted)]" /></Chip>
          <Popover anchorRef={domainRef} open={domainOpen} onClose={() => setDomainOpen(false)} className="min-w-[200px] py-1">
            {domains.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No domains exist yet. Create one in Discover.</div>}
            {f.domain && <button type="button" onClick={() => { setF({ ...f, domain: "" }); setDomainOpen(false); }} className="flex h-8 w-full cursor-pointer items-center px-3 text-left text-[var(--link)] hover:bg-[var(--hover)]">Clear</button>}
            {domains.map((d) => <button key={d.id} type="button" onClick={() => { setF({ ...f, domain: d.name }); setDomainOpen(false); }} className={cx("flex h-8 w-full cursor-pointer items-center px-3 text-left hover:bg-[var(--hover)]", f.domain === d.name && "text-[var(--accent-text)]")}>{d.name}</button>)}
          </Popover>
        </span>
        <Chip selected={f.mine} onClick={() => toggle("mine")}>Owned by me</Chip>
        <Chip selected={f.since === 7 * DAY} onClick={() => daysChip(7 * DAY)}>Modified this week</Chip>
        <Chip selected={f.favorites} onClick={() => toggle("favorites")} icon={<Star className="text-[var(--warn)]" />}>Favorited</Chip>
        <Chip selected={f.certified} onClick={() => toggle("certified")} icon={<BadgeCheck className="text-[var(--accent-text)]" />}>Certified</Chip>
        <Chip selected={f.popular} onClick={() => toggle("popular")} icon={<Flame className="text-[var(--err)]" />}>Popular</Chip>
      </div>

      <div className="flex gap-6">
        {panel && (
          <aside aria-label="Filters" className="w-[260px] shrink-0 rounded-lg border border-[var(--line)] bg-[var(--panel)] px-4 py-2 self-start">
            <FilterSection title="Owner"><Input value={f.owner} onChange={(e) => setF({ ...f, owner: e.target.value, mine: false })} placeholder="Search users" aria-label="Search users" wrapperClassName="w-full" /></FilterSection>
            <FilterSection title="Status">
              <CheckLine checked={f.certified} onChange={() => toggle("certified")}><BadgeCheck size={16} className="text-[var(--accent-text)]" />Certified</CheckLine>
              <CheckLine checked={f.deprecated} onChange={() => toggle("deprecated")}>Deprecated</CheckLine>
              <CheckLine checked={f.favorites} onChange={() => toggle("favorites")}><Star size={16} className="text-[var(--warn)]" />Favorited</CheckLine>
              <CheckLine checked={f.popular} onChange={() => toggle("popular")}><Flame size={16} className="text-[var(--err)]" />Popular</CheckLine>
            </FilterSection>
            <FilterSection title="Last modified">
              {([[DAY, "Within 24 hours"], [7 * DAY, "Within 7 days"], [30 * DAY, "Within 30 days"]] as const).map(([ms, label]) => (
                <label key={ms} className="flex h-7 cursor-pointer items-center gap-2"><input type="radio" name="since" checked={f.since === ms} onChange={() => setF({ ...f, since: ms })} className="size-4" />{label}</label>
              ))}
              {f.since && <button type="button" onClick={() => setF({ ...f, since: null })} className="mt-1 cursor-pointer text-[var(--link)] hover:underline">Clear</button>}
            </FilterSection>
            <FilterSection title="Tags"><Input value={f.tag} onChange={(e) => setF({ ...f, tag: e.target.value })} placeholder="Search tags" aria-label="Search tags" wrapperClassName="w-full" /></FilterSection>
            <FilterSection title="Domains">
              <Select value={f.domain} onChange={(domain) => setF({ ...f, domain })} className="w-full" placeholder={`Search ${domains.length} domains`} options={[{ value: "", label: "Any domain" }, ...domains.map((d) => ({ value: d.name, label: d.name }))]} aria-label="Domain" />
            </FilterSection>
            {filtered && <Button variant="link" onClick={clearAll} className="my-2">Clear all filters</Button>}
          </aside>
        )}

        <div className="min-w-0 flex-1">
          <div className="mb-2 flex min-h-8 flex-wrap items-center gap-x-2">
            <h2 className="flex-1 text-[14px] font-semibold">{filtered ? "Search results" : "All dashboards"}{items && <span className="ml-2 font-normal text-[var(--muted)]">{shown.length}</span>}</h2>
            <FeedbackLink area="Dashboards" />
            <Menu align="end" trigger={<Button variant="ghost" iconRight={<ChevronDown />}>{SORTS.find((o) => o.value === sort)?.label}</Button>}
              items={SORTS.map((o) => ({ label: o.label, onSelect: () => setSort(o.value) }))} />
            <Menu align="end" trigger={<Button variant="ghost" icon={layout === "list" ? <LayoutList /> : <LayoutGrid />} iconRight={<ChevronDown />}>{layout === "list" ? "List" : "Grid"}</Button>}
              items={[{ label: "List", icon: <LayoutList />, onSelect: () => setLayout("list") }, { label: "Grid", icon: <LayoutGrid />, onSelect: () => setLayout("grid") }]} />
          </div>
          {error && <div className="mb-2 flex items-center gap-2 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]" role="alert">{error}<button type="button" className="ml-auto cursor-pointer underline" onClick={() => setError(null)}>Dismiss</button></div>}

          {layout === "list" && (
            <div className="rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
              <Table columns={columns} rows={shown} rowKey={(d) => d.id} onRowClick={open} loading={items === null && !error} empty={items === null ? null : empty} />
            </div>
          )}
          {layout === "grid" && items === null && !error && <div className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-3">{Array.from({ length: 6 }, (_, i) => <div key={i} className="ls-skeleton h-[172px]" />)}</div>}
          {layout === "grid" && items !== null && shown.length === 0 && empty}
          {layout === "grid" && items !== null && shown.length > 0 && (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-3">
              {shown.map((d) => (
                <div key={d.id} onClick={() => open(d)} className="group/row cursor-pointer rounded-lg border border-[var(--line)] bg-[var(--panel)] p-3 shadow-[var(--shadow-card)] transition-[border-color,box-shadow] hover:border-[var(--accent-3-line)] hover:shadow-[0_0_28px_-12px_var(--accent-3)]">
                  <div className="mb-3 flex h-24 items-center justify-center rounded-md border border-[var(--divider)] bg-[var(--surface-1)]"><EmptyArt kind="chart" size={72} /></div>
                  <div className="flex items-center gap-1">
                    <div className="min-w-0 flex-1">{nameCell(d)}</div>
                    {actions(d)}
                  </div>
                  <div className="mt-2 flex items-center gap-2 text-[12px] text-[var(--muted)]">{stateBadge(d)}<span className="min-w-0 truncate">{ownerLabel(d.owner)}, modified {timeAgo(d.updated_at)}</span></div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {deleting && (
        <Dialog title="Move dashboard to trash" onClose={() => !trashing && setDeleting(null)} footer={<><Button onClick={() => setDeleting(null)} disabled={trashing}>Cancel</Button>
          <Button variant="danger" loading={trashing} onClick={() => void trash(deleting)}>Move to trash</Button></>}>
          <p><span className="break-words font-semibold">{deleting.name}</span> moves to the Trash. It stays there for 30 days, and you can restore it from the workspace Trash until then.</p>
          <p className="mt-2 text-[var(--muted)]">While it is in the Trash nobody can open it, its published version is not shown, and its refresh schedules are paused.</p>
        </Dialog>
      )}
      {importing && <ImportDialog mode="create" onClose={() => setImporting(false)} onCreated={(d) => { setImporting(false); router.push(`/dashboards/${d.id}`); }} />}
      {gallery && (
        <Dialog title="Samples gallery" onClose={() => setGallery(false)} width={780} description="Start from a ready made dashboard. Samples use generated data, so they work on any workspace.">
          <div className="grid grid-cols-3 gap-3">
            {TEMPLATES.map((t) => (
              <div key={t.id} className="flex flex-col rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 transition-colors hover:border-[var(--accent-line)]">
                <IconTile icon={<LayoutDashboard />} hue={TEMPLATE_HUE[t.id] ?? "blue"} size="lg" glow className="mb-3" />
                <div className="font-semibold">{t.name}</div>
                <p className="mt-1 flex-1 text-[var(--muted)]">{t.description}</p>
                {t.charts.length > 0 && <div className="mt-2 flex flex-wrap gap-1">{t.charts.map((c) => <Badge key={c}>{c}</Badge>)}</div>}
                <Button className="mt-3" variant={t.id === "blank" ? "default" : "primary"} loading={busy === t.id} disabled={busy !== null && busy !== t.id}
                  onClick={() => create(t.id, t.id === "blank" ? `New Dashboard ${localStamp()}` : `${t.name} ${localStamp()}`, normalizeDefinition(t.build()))}>Use this sample</Button>
              </div>
            ))}
          </div>
        </Dialog>
      )}
    </Page>
  );
}
