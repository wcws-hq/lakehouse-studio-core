// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { BadgeCheck, Check, ChevronDown, Columns3, Database, Flame, Info, LayoutGrid, List, MessageCircle, Plus, Rows3, SlidersVertical, Star, User, X, History, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { AI_SLUG } from "@/lib/brand";
import { VyxMark } from "@/components/auth/BrandMark";
import { Badge, Button, Chip, IconButton, IconTile, Menu, Page, PageHeader, Popover, SearchInput, Skeleton, Table, EmptyState, cx, hueBg, toast, type Column } from "@/components/shell";
import { Check as CheckBox, ErrorBanner, useFetch } from "@/components/admin/ui";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { LearnMore } from "@/components/help/LearnMore";
import { useAiStatus } from "../useAiStatus";
import ConnectDataDialog from "./ConnectDataDialog";
import SpaceDetailsPanel from "./SpaceDetailsPanel";
import { ago, type VyxSpace } from "./types";
import { FilterSection, UsageBars, spaceHue, useStored } from "./ui";
import { VyxIcon } from "./VyxIcon";

type SortKey = "relevance" | "name" | "modified";
type ViewKey = "list" | "detail" | "grid";
type ColKey = "description" | "modified" | "viewed" | "owner" | "tags" | "engine" | "tables";
type Within = "" | "24h" | "7d" | "30d";
type Filters = { owner: string[]; certified: boolean; deprecated: boolean; favorited: boolean; shared: boolean; popular: boolean; within: Within; tags: string[]; domain: string; ownedByMe: boolean; weekly: boolean };

const NO_FILTERS: Filters = { owner: [], certified: false, deprecated: false, favorited: false, shared: false, popular: false, within: "", tags: [], domain: "", ownedByMe: false, weekly: false };
const COLS: { key: ColKey; label: string; width?: string }[] = [
  { key: "description", label: "Description" }, { key: "modified", label: "Modified", width: "130px" }, { key: "viewed", label: "Viewed", width: "130px" },
  { key: "owner", label: "Owner", width: "170px" }, { key: "tags", label: "Tags", width: "200px" }, { key: "engine", label: "Engine", width: "110px" }, { key: "tables", label: "Tables", width: "80px" },
];
const DEFAULT_COLS: ColKey[] = ["description", "modified", "owner", "tags"];
const HOURS: Record<Exclude<Within, "">, number> = { "24h": 24, "7d": 168, "30d": 720 };
const POPULAR_AT = 3;
const SORT_LABEL: Record<SortKey, string> = { relevance: "Relevance", name: "Name", modified: "Modified" };
const VIEW_LABEL: Record<ViewKey, string> = { list: "List", detail: "Detail", grid: "Grid" };

function SpaceTile({ space, size = "sm" }: { space: VyxSpace; size?: "xs" | "sm" | "md" | "lg" }) {
  return <IconTile icon={<VyxIcon />} hue={spaceHue(space.id)} size={size} />;
}

function Tags({ tags }: { tags: string[] }) {
  if (tags.length === 0) return <span className="text-[var(--faint)]">-</span>;
  return <span className="flex min-w-0 gap-1 overflow-hidden">{tags.map((t) => <Badge key={t} className="min-w-0 truncate">{t}</Badge>)}</span>;
}

function FavButton({ space, onToggle }: { space: VyxSpace; onToggle: (s: VyxSpace) => void }) {
  return (
    <IconButton size="sm" label={space.favorite ? "Remove from favorites" : "Add to favorites"} active={space.favorite} onClick={(e) => { e.stopPropagation(); onToggle(space); }}
      icon={<Star className={space.favorite ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />}
      className={cx(!space.favorite && "opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100 group-hover/card:opacity-100 group-focus-within/card:opacity-100")} />
  );
}

function PreviewButton({ onOpen }: { onOpen: () => void }) {
  return (
    <IconButton size="sm" label="Preview" icon={<Info />} onClick={(e) => { e.stopPropagation(); onOpen(); }}
      className="opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100 group-hover/card:opacity-100 group-focus-within/card:opacity-100" />
  );
}

function CertMark({ space }: { space: VyxSpace }) {
  if (space.certification === "certified") return <span title="Certified" className="shrink-0 text-[var(--info)]"><BadgeCheck size={14} /></span>;
  if (space.certification === "deprecated") return <span title="Deprecated" className="shrink-0 text-[var(--warn)]"><TriangleAlert size={14} /></span>;
  return null;
}

function Meta({ icon, children }: { icon: ReactNode; children: ReactNode }) {
  return <span className="inline-flex min-w-0 items-center gap-1.5 [&_svg]:size-3.5 [&_svg]:shrink-0">{icon}<span className="truncate">{children}</span></span>;
}

export default function VyxListPage() {
  const router = useRouter();
  const canChange = useCanChange();
  const params = useSearchParams();
  const { data, error, reload } = useFetch<{ items: VyxSpace[] }>("/api/vyx/spaces");
  const status = useAiStatus();
  const [spaces, setSpaces] = useState<VyxSpace[] | null>(null);
  const [search, setSearch] = useState("");
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [panelOpen, setPanelOpen] = useState(false);
  const [sort, setSort] = useStored<SortKey>(`ls-${AI_SLUG}-sort`, "relevance");
  const [view, setView] = useStored<ViewKey>(`ls-${AI_SLUG}-view`, "list");
  const [cols, setCols] = useStored<ColKey[]>(`ls-${AI_SLUG}-cols`, DEFAULT_COLS);
  const [bannerGone, setBannerGone] = useStored<boolean>(`ls-${AI_SLUG}-banner`, false);
  const [details, setDetails] = useState<string | null>(null);
  // The New menu opens this page with ?create=1. The dialog follows the URL: the page is kept alive between visits, so state set only at first render would never open it again.
  const [opened, setCreating] = useState(false);
  const creating = opened || params.get("create") === "1";

  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { if (data) setSpaces(data.items); }, [data]);

  const me = useFetch<{ username: string }>("/api/auth/me");
  const username = me.data?.username ?? null;

  const toggleFavorite = useCallback(async (s: VyxSpace) => {
    setSpaces((all) => all && all.map((x) => (x.id === s.id ? { ...x, favorite: !s.favorite } : x)));
    try { await api(`/api/vyx/spaces/${s.id}`, { method: "PATCH", body: JSON.stringify({ favorite: !s.favorite }) }); } catch (e) { toast.error(e); reload(); }
  }, [reload]);

  const owners = useMemo(() => [...new Set((spaces ?? []).map((s) => s.owner))].sort(), [spaces]);
  const allTags = useMemo(() => [...new Set((spaces ?? []).flatMap((s) => s.tags))].sort(), [spaces]);
  const domains = useMemo(() => [...new Set((spaces ?? []).map((s) => s.domain).filter(Boolean))].sort(), [spaces]);

  const [now] = useState(() => Date.now());
  const shown = useMemo(() => {
    const q = search.trim().toLowerCase();
    const f = filters;
    const list = (spaces ?? []).filter((s) => {
      if (q && !(s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q) || s.tags.some((t) => t.toLowerCase().includes(q)) || s.owner.toLowerCase().includes(q))) return false;
      if (f.owner.length && !f.owner.includes(s.owner)) return false;
      if (f.ownedByMe && s.owner !== username) return false;
      if (f.shared && !s.shared_with_me) return false;
      if (f.favorited && !s.favorite) return false;
      if (f.popular && s.conversation_count < POPULAR_AT) return false;
      const certs = [f.certified && "certified", f.deprecated && "deprecated"].filter(Boolean);
      if (certs.length && !certs.includes(s.certification)) return false;
      const ageH = (now - new Date(s.updated_at).getTime()) / 3_600_000;
      if (f.weekly && ageH > 168) return false;
      if (f.within && ageH > HOURS[f.within]) return false;
      if (f.tags.length && !f.tags.every((t) => s.tags.includes(t))) return false;
      if (f.domain && s.domain !== f.domain) return false;
      return true;
    });
    const byModified = (a: VyxSpace, b: VyxSpace) => b.updated_at.localeCompare(a.updated_at);
    if (sort === "name") return list.sort((a, b) => a.name.localeCompare(b.name));
    if (sort === "modified") return list.sort(byModified);
    return list.sort((a, b) => {
      const starts = (s: VyxSpace) => (q && s.name.toLowerCase().startsWith(q) ? 1 : 0);
      return starts(b) - starts(a) || Number(b.favorite) - Number(a.favorite) || byModified(a, b);
    });
  }, [spaces, search, filters, sort, username, now]);

  const active = JSON.stringify(filters) !== JSON.stringify(NO_FILTERS) || search !== "";
  const set = (patch: Partial<Filters>) => setFilters((f) => ({ ...f, ...patch }));
  const detailSpace = spaces?.find((s) => s.id === details) ?? null;
  const open = (s: VyxSpace) => router.push(`/vyx/${s.id}`);
  const mark = (on: boolean) => (on ? <Check /> : <span />);

  const cell = (s: VyxSpace, k: ColKey): ReactNode => {
    switch (k) {
      case "description": return <span className="block truncate text-[var(--muted)]" title={s.description}>{s.description || "-"}</span>;
      case "modified": return <span className="block truncate text-[var(--muted)]">{ago(s.updated_at)}</span>;
      case "viewed": return <span className="block truncate text-[var(--muted)]">{s.viewed_at ? ago(s.viewed_at) : "-"}</span>;
      case "owner": return <span className="flex min-w-0 items-center gap-1.5"><User size={14} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{s.owner}</span></span>;
      case "tags": return <Tags tags={s.tags} />;
      case "engine": return <Badge tone="cyan" icon={<Database />}>{s.engine}</Badge>;
      case "tables": return <span className="tnum">{s.tables.length}</span>;
    }
  };

  const columns: Column<VyxSpace>[] = [
    {
      key: "name", header: "Name", width: "28%",
      cell: (s) => (
        <span className="flex min-w-0 items-center gap-2.5">
          <SpaceTile space={s} />
          <Link href={`/vyx/${s.id}`} onClick={(e) => e.stopPropagation()} className="truncate font-medium hover:text-[var(--accent-text)] hover:underline">{s.name}</Link>
          <CertMark space={s} /><UsageBars count={s.conversation_count} />
        </span>
      ),
    },
    ...COLS.filter((c) => cols.includes(c.key)).map((c): Column<VyxSpace> => ({ key: c.key, header: c.label, width: c.width, cell: (s) => cell(s, c.key), align: c.key === "tables" ? "right" : undefined })),
    {
      key: "actions", width: "76px", align: "right",
      header: (
        <Menu align="end" trigger={<IconButton size="sm" label="Select columns" icon={<Columns3 />} />}
          items={COLS.map((c) => ({ label: c.label, icon: mark(cols.includes(c.key)), onSelect: () => setCols(cols.includes(c.key) ? cols.filter((k) => k !== c.key) : COLS.filter((x) => x.key === c.key || cols.includes(x.key)).map((x) => x.key)) }))} />
      ),
      cell: (s) => <span className="flex items-center justify-end gap-0.5"><FavButton space={s} onToggle={toggleFavorite} /><PreviewButton onOpen={() => setDetails(s.id)} /></span>,
    },
  ];

  const loading = spaces === null && !error;
  const cardKey = (e: KeyboardEvent, s: VyxSpace) => { if (e.key === "Enter" && e.target === e.currentTarget) open(s); };

  return (
    <Page className="flex min-h-full gap-4">
      <div className="min-w-0 flex-1">
        <PageHeader title="Vyx" icon={<VyxIcon />} iconHue="violet"
          description="Ask questions about your data in plain language. A space gathers the tables, instructions and certified examples Vyx may use."
          actions={<>
            <LearnMore doc="vyx" anchor="spaces" />
            <FeedbackLink area="Vyx" />
            <Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => setCreating(true)}>New</Button>
          </>} />

        <div className="flex flex-wrap items-center gap-2">
          <IconButton label="Show all filters" icon={<SlidersVertical />} active={panelOpen} aria-expanded={panelOpen} onClick={() => setPanelOpen((o) => !o)} className="border border-[var(--control-border)]" />
          <SearchInput value={search} onValueChange={setSearch} placeholder="Search Vyx spaces" aria-label="Search Vyx spaces" wrapperClassName="w-[300px] max-w-full" />
          <span className="mx-1 hidden h-5 w-px bg-[var(--divider)] lg:block" />
          <DomainChip domains={domains} value={filters.domain} onChange={(domain) => set({ domain })} />
          <Chip selected={filters.ownedByMe} onClick={() => set({ ownedByMe: !filters.ownedByMe })} icon={<User className="text-[var(--accent-text)]" />}>Owned by me</Chip>
          <Chip selected={filters.weekly} onClick={() => set({ weekly: !filters.weekly })} icon={<History className="text-[var(--accent-3)]" />}>Modified this week</Chip>
          <Chip selected={filters.favorited} onClick={() => set({ favorited: !filters.favorited })} icon={<Star className="text-[var(--warn)]" />}>Favorited</Chip>
          <Chip selected={filters.certified} onClick={() => set({ certified: !filters.certified })} icon={<BadgeCheck className="text-[var(--info)]" />}>Certified</Chip>
          <Chip selected={filters.popular} onClick={() => set({ popular: !filters.popular })} icon={<Flame className="text-[var(--err)]" />}>Popular</Chip>
        </div>

        <div className="mt-4 flex gap-6">
          {panelOpen && (
            <aside aria-label="Filters" className="w-[248px] shrink-0 rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] p-4">
              <FilterSection title="Owner">
                <OwnerFilter owners={owners} value={filters.owner} onChange={(owner) => set({ owner })} />
              </FilterSection>
              <FilterSection title="Status">
                <CheckBox checked={filters.certified} onChange={(v) => set({ certified: v })}><span className="flex items-center gap-1.5"><BadgeCheck size={16} className="text-[var(--info)]" />Certified</span></CheckBox>
                <CheckBox checked={filters.deprecated} onChange={(v) => set({ deprecated: v })}><span className="flex items-center gap-1.5"><TriangleAlert size={16} className="text-[var(--warn)]" />Deprecated</span></CheckBox>
                <CheckBox checked={filters.favorited} onChange={(v) => set({ favorited: v })}><span className="flex items-center gap-1.5"><Star size={16} className="text-[var(--warn)]" />Favorited</span></CheckBox>
                <CheckBox checked={filters.shared} onChange={(v) => set({ shared: v })}><span className="flex items-center gap-1.5"><User size={16} className="text-[var(--accent-text)]" />Shared with me</span></CheckBox>
                <CheckBox checked={filters.popular} onChange={(v) => set({ popular: v })}><span className="flex items-center gap-1.5"><Flame size={16} className="text-[var(--err)]" />Popular</span></CheckBox>
              </FilterSection>
              <FilterSection title="Last modified">
                {([["24h", "Within 24 hours"], ["7d", "Within 7 days"], ["30d", "Within 30 days"]] as const).map(([v, label]) => (
                  <label key={v} className="flex min-h-6 cursor-pointer items-center gap-2.5">
                    <input type="radio" name="within" checked={filters.within === v} onChange={() => set({ within: v })} onClick={() => filters.within === v && set({ within: "" })}
                      className="size-4 shrink-0 cursor-pointer appearance-none rounded-full border border-[var(--control-border)] bg-[var(--surface-2)] checked:border-[5px] checked:border-[var(--accent)] focus-visible:shadow-[0_0_0_3px_var(--ring)]" />{label}
                  </label>
                ))}
              </FilterSection>
              <FilterSection title="Tags">
                {allTags.length === 0 ? <p className="text-[var(--muted)]">No tags yet. Add tags from the details of a space.</p> : allTags.map((t) => (
                  <CheckBox key={t} checked={filters.tags.includes(t)} onChange={(v) => set({ tags: v ? [...filters.tags, t] : filters.tags.filter((x) => x !== t) })}>{t}</CheckBox>
                ))}
              </FilterSection>
              <FilterSection title="Domains">
                {domains.length === 0 ? <p className="text-[var(--muted)]">No domains yet. Set one in the About tab of a space.</p> : domains.map((d) => (
                  <CheckBox key={d} checked={filters.domain === d} onChange={(v) => set({ domain: v ? d : "" })}>{d}</CheckBox>
                ))}
              </FilterSection>
            </aside>
          )}

          <div className="min-w-0 flex-1">
            {status.data && !status.data.ready && (
              <div role="status" className="mb-4 flex items-start gap-2.5 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5">
                <TriangleAlert size={16} className="mt-0.5 shrink-0 text-[var(--warn)]" aria-hidden />
                <span>No model is configured, so questions cannot be answered yet. <Link href="/ai-gateway" className="text-[var(--link)] underline">Set one up in AI Gateway</Link>. You can create spaces in the meantime.</span>
              </div>
            )}
            {!bannerGone && (
              <section className="relative mb-4 flex flex-wrap items-center gap-4 overflow-hidden rounded-xl border border-[var(--accent-2-line)] bg-[var(--accent-2-bg)] p-4">
                <span aria-hidden className="pointer-events-none absolute -right-10 -top-16 size-48 rounded-full bg-[var(--accent-2)] opacity-[0.12] blur-3xl" />
                <VyxMark size={40} glow className="shrink-0" />
                <div className="relative min-w-0 flex-1 basis-48">
                  <div className="text-[15px] font-semibold">Make your spaces more accurate</div>
                  <div className="mt-0.5 text-[var(--muted)]">Add instructions and certified example queries to a space, then run benchmarks to measure how often it gets the answer right.</div>
                </div>
                <Button variant="primary" className="relative" disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => setCreating(true)}>Create a space</Button>
                <IconButton size="sm" label="Dismiss" icon={<X />} onClick={() => setBannerGone(true)} className="relative" />
              </section>
            )}

            <div className="mb-2 flex h-9 items-center gap-1">
              <h2 className="flex-1 text-[16px] font-semibold">All spaces{spaces ? <span className="ml-2 text-[13px] font-normal text-[var(--muted)] tnum">{active ? `${shown.length} of ${spaces.length}` : spaces.length}</span> : null}</h2>
              <Menu align="end" trigger={<Button variant="ghost" iconRight={<ChevronDown />}>{SORT_LABEL[sort]}</Button>}
                items={(Object.keys(SORT_LABEL) as SortKey[]).map((k) => ({ label: SORT_LABEL[k], icon: mark(sort === k), onSelect: () => setSort(k) }))} />
              <Menu align="end" trigger={<Button variant="ghost" icon={{ list: <List />, detail: <Rows3 />, grid: <LayoutGrid /> }[view]} iconRight={<ChevronDown />}>{VIEW_LABEL[view]}</Button>}
                items={[
                  { label: "List", icon: <List />, trailing: view === "list" ? <Check size={16} /> : undefined, onSelect: () => setView("list") },
                  { label: "Detail", icon: <Rows3 />, trailing: view === "detail" ? <Check size={16} /> : undefined, onSelect: () => setView("detail") },
                  { label: "Grid", icon: <LayoutGrid />, trailing: view === "grid" ? <Check size={16} /> : undefined, onSelect: () => setView("grid") },
                ]} />
            </div>

            {error && <ErrorBanner>{error}</ErrorBanner>}
            {spaces && shown.length === 0 && (
              <EmptyState icon={active ? undefined : <VyxMark size={72} glow />} art="search" title={active ? "No spaces match your search or filters" : "No Vyx spaces yet"}
                description={active ? "Try a different search or clear the filters." : "Create a space, connect the tables it may use, and ask questions in plain language."}
                action={active ? <Button onClick={() => { setSearch(""); setFilters(NO_FILTERS); }}>Clear search and filters</Button> : canChange ? <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New</Button> : undefined} />
            )}

            {view === "list" && (loading || (spaces && shown.length > 0)) && (
              <Table columns={columns} rows={shown} rowKey={(s) => s.id} onRowClick={open} loading={loading} selectedKey={details} />
            )}

            {view === "detail" && loading && <div className="space-y-2"><Skeleton className="h-[88px] rounded-xl" /><Skeleton className="h-[88px] rounded-xl" /><Skeleton className="h-[88px] rounded-xl" /></div>}
            {view === "detail" && spaces && shown.length > 0 && (
              <div className="space-y-2">
                {shown.map((s) => (
                  <div key={s.id} role="button" tabIndex={0} onClick={() => open(s)} onKeyDown={(e) => cardKey(e, s)}
                    className="group/card relative flex cursor-pointer gap-3 rounded-xl border border-[var(--divider)] bg-[var(--surface-1)] p-4 transition-colors hover:border-[var(--line-strong)] hover:bg-[var(--hover)] focus-visible:border-[var(--accent)]">
                    <SpaceTile space={s} size="md" />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2 pr-16"><span className="truncate font-semibold">{s.name}</span><CertMark space={s} /><UsageBars count={s.conversation_count} /></div>
                      {s.description && <div className="mt-1 line-clamp-2 text-[var(--muted)]">{s.description}</div>}
                      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-[var(--muted)]">
                        <Meta icon={<Database />}>{s.engine}, {s.tables.length} table{s.tables.length === 1 ? "" : "s"}</Meta>
                        <Meta icon={<History />}>Modified {ago(s.updated_at)}</Meta>
                        <Meta icon={<User />}>{s.owner}</Meta>
                        {s.conversation_count > 0 && <Meta icon={<MessageCircle />}>{s.conversation_count} conversation{s.conversation_count === 1 ? "" : "s"}</Meta>}
                        {s.tags.map((t) => <Badge key={t}>{t}</Badge>)}
                      </div>
                    </div>
                    <div className="absolute right-3 top-3 flex gap-0.5"><FavButton space={s} onToggle={toggleFavorite} /><PreviewButton onOpen={() => setDetails(s.id)} /></div>
                  </div>
                ))}
              </div>
            )}

            {view === "grid" && loading && <div className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-4"><Skeleton className="h-[200px] rounded-xl" /><Skeleton className="h-[200px] rounded-xl" /><Skeleton className="h-[200px] rounded-xl" /></div>}
            {view === "grid" && spaces && shown.length > 0 && (
              <div className="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-4">
                {shown.map((s) => (
                  <div key={s.id} role="button" tabIndex={0} onClick={() => open(s)} onKeyDown={(e) => cardKey(e, s)}
                    className="group/card relative flex cursor-pointer flex-col overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--surface-1)] shadow-[var(--shadow-card)] transition-[border-color,box-shadow,transform] hover:-translate-y-0.5 hover:border-[var(--line-strong)] hover:shadow-[var(--glow-soft)] focus-visible:border-[var(--accent)]">
                    <div className="relative flex h-[84px] items-center justify-center" style={{ background: `linear-gradient(135deg, ${hueBg(spaceHue(s.id))}, transparent 80%)` }}>
                      <SpaceTile space={s} size="lg" />
                      <div className="absolute right-2 top-2 flex gap-0.5"><FavButton space={s} onToggle={toggleFavorite} /><PreviewButton onOpen={() => setDetails(s.id)} /></div>
                    </div>
                    <div className="flex flex-1 flex-col gap-1.5 p-4">
                      <div className="flex items-center gap-1.5"><span className="truncate font-semibold">{s.name}</span><CertMark space={s} /></div>
                      <div className="line-clamp-2 min-h-10 text-[var(--muted)]">{s.description || "No description yet."}</div>
                      <div className="mt-auto flex flex-wrap items-center gap-x-3 gap-y-1 pt-2 text-[12px] text-[var(--muted)]">
                        <Badge tone="cyan" icon={<Database />}>{s.engine}</Badge>
                        <Meta icon={<History />}>{ago(s.updated_at)}</Meta>
                        <UsageBars count={s.conversation_count} />
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {detailSpace && (
        <SpaceDetailsPanel space={detailSpace} onClose={() => setDetails(null)} onFavorite={toggleFavorite}
          onChanged={(s) => setSpaces((all) => all && all.map((x) => (x.id === s.id ? { ...x, ...s } : x)))}
          onDeleted={() => { setDetails(null); reload(); }} onCloned={(s) => router.push(`/vyx/${s.id}`)} />
      )}
      {creating && (
        <ConnectDataDialog onClose={() => { setCreating(false); if (params.get("create")) router.replace("/vyx"); }}
          onConfirm={async (engine, tables) => {
            const s = await api<VyxSpace>("/api/vyx/spaces", { method: "POST", body: JSON.stringify({ engine, tables }) });
            toast.success("Space created");
            router.push(`/vyx/${s.id}?sp=context`);
          }} />
      )}
    </Page>
  );
}

function DomainChip({ domains, value, onChange }: { domains: string[]; value: string; onChange: (v: string) => void }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const anchor = useRef<HTMLSpanElement>(null);
  const list = domains.filter((d) => d.toLowerCase().includes(q.toLowerCase()));
  return (
    <>
      <span ref={anchor} className="inline-flex">
        <Chip selected={!!value} onClick={() => setOpen((o) => !o)}>{value || "Domain"}<ChevronDown className="text-[var(--muted)]" /></Chip>
      </span>
      <Popover anchorRef={anchor} open={open} onClose={() => { setOpen(false); setQ(""); }} className="w-[260px] p-2">
        <SearchInput autoFocus value={q} onValueChange={setQ} placeholder="Search domains" aria-label="Search domains" wrapperClassName="w-full" />
        {list.length === 0 ? <div className="py-3 text-center text-[var(--muted)]">{domains.length === 0 ? "No domains yet" : "No results found"}</div> : list.map((d) => (
          <button key={d} type="button" onClick={() => { onChange(d === value ? "" : d); setOpen(false); setQ(""); }} className="mt-1 flex h-8 w-full cursor-pointer items-center gap-2 rounded-md px-2 text-left hover:bg-[var(--hover)]">
            <span className="flex-1 truncate">{d}</span>{d === value && <Check size={14} className="text-[var(--accent-text)]" />}
          </button>
        ))}
      </Popover>
    </>
  );
}

function OwnerFilter({ owners, value, onChange }: { owners: string[]; value: string[]; onChange: (v: string[]) => void }) {
  const [q, setQ] = useState("");
  const list = owners.filter((o) => o.toLowerCase().includes(q.toLowerCase()));
  return (
    <div>
      <SearchInput value={q} onValueChange={setQ} placeholder="Search users" aria-label="Search users" wrapperClassName="w-full" />
      <div className="mt-2 max-h-[140px] space-y-1.5 overflow-auto">
        {list.map((o) => <CheckBox key={o} checked={value.includes(o)} onChange={(v) => onChange(v ? [...value, o] : value.filter((x) => x !== o))}>{o}</CheckBox>)}
        {list.length === 0 && <p className="py-1 text-[var(--muted)]">No users found</p>}
      </div>
    </div>
  );
}
