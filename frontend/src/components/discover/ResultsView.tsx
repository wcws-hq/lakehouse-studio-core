// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check, ChevronDown, Clock, Columns3, Database, Eye, List, PanelTop, User } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, Menu, Skeleton, Spinner, Table, cx, hueColor, type Column } from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { errorMessage, timeAgo } from "@/components/workspace/ui";
import { CertifiedMark, TYPE_HUE, TYPE_PLURAL, TYPE_SINGULAR, TypeTile, locationOf } from "./bits";
import { Markdown } from "./Cards";
import { apiParams, type Parsed } from "./query";
import type { Asset, Domain, SearchResult } from "./types";

type ColKey = "location" | "modified" | "viewed" | "owner" | "tags";
const COLS: { key: ColKey; label: string; width: string }[] = [
  { key: "location", label: "Location", width: "22%" }, { key: "modified", label: "Modified", width: "13%" }, { key: "viewed", label: "Viewed", width: "13%" },
  { key: "owner", label: "Owner", width: "14%" }, { key: "tags", label: "Tags", width: "16%" },
];
const DEFAULT_COLS: ColKey[] = ["location", "modified", "owner", "tags"];

const SORTS: [string, string][] = [["relevance", "Relevance"], ["popular", "Popularity"], ["recent", "Recently modified"], ["name", "Name"]];

function resultsTitle(p: Parsed): string {
  if (p.type) return TYPE_PLURAL[p.type] ?? "Results";
  if (p.certified) return "Certified";
  if (p.favorite) return "Favorites";
  return "Results";
}

function ResultsSkeleton() {
  return (
    <ul className="flex flex-col gap-3" aria-label="Loading results">
      {[0, 1, 2, 3].map((i) => (
        <li key={i} className="flex gap-3 rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4">
          <Skeleton className="size-8 rounded-lg" />
          <div className="flex min-w-0 flex-1 flex-col gap-2"><Skeleton className="h-4 w-[44%]" /><Skeleton className="h-3 w-[30%]" /><Skeleton className="h-3 w-[62%]" /></div>
        </li>
      ))}
    </ul>
  );
}

export default function ResultsView({ parsed, domains, sort, view, selectedId, version, onSort, onView, onSelect, onFacets, header }: {
  parsed: Parsed; domains: Domain[]; sort: string; view: "detail" | "list"; selectedId: string | null; version: number;
  onSort: (s: string) => void; onView: (v: "detail" | "list") => void; onSelect: (id: string | null) => void; onFacets: (r: SearchResult) => void; header?: React.ReactNode;
}) {
  const [items, setItems] = useState<Asset[]>([]);
  const [total, setTotal] = useState(0);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cols, setCols] = useState<ColKey[]>(() => {
    if (typeof window === "undefined") return DEFAULT_COLS;
    try { return (JSON.parse(localStorage.getItem("ls-discover-cols") ?? "null") as ColKey[] | null) ?? DEFAULT_COLS; } catch { return DEFAULT_COLS; }
  });
  const sentinel = useRef<HTMLDivElement>(null);
  const key = useMemo(() => `${apiParams(parsed, domains, sort, 0)}`, [parsed, domains, sort]);
  const loading = loadedKey !== `${key}|${version}`;
  const onFacetsRef = useRef(onFacets);
  useEffect(() => { onFacetsRef.current = onFacets; });

  useEffect(() => {
    let live = true;
    api<SearchResult>(`/api/discover/search?${key}`)
      .then((r) => { if (live) { setItems(r.items); setTotal(r.total); setError(null); onFacetsRef.current(r); } })
      .catch((e) => { if (live) { setItems([]); setTotal(0); setError(errorMessage(e)); } })
      .finally(() => { if (live) setLoadedKey(`${key}|${version}`); });
    return () => { live = false; };
  }, [key, version]);

  const loadMore = async () => {
    if (more || loading || items.length >= total) return;
    setMore(true);
    try {
      const r = await api<SearchResult>(`/api/discover/search?${apiParams(parsed, domains, sort, items.length)}`);
      setItems((cur) => [...cur, ...r.items]);
    } catch (e) { setError(errorMessage(e)); } finally { setMore(false); }
  };
  const loadRef = useRef(loadMore);
  useEffect(() => { loadRef.current = loadMore; });
  useEffect(() => {
    const el = sentinel.current;
    if (!el) return;
    const io = new IntersectionObserver((es) => { if (es[0].isIntersecting) void loadRef.current(); }, { rootMargin: "200px" });
    io.observe(el);
    return () => io.disconnect();
  }, [items.length, total, loading]);

  const toggleCol = (k: ColKey) => {
    const next = cols.includes(k) ? cols.filter((c) => c !== k) : COLS.map((c) => c.key).filter((c) => c === k || cols.includes(c));
    setCols(next);
    localStorage.setItem("ls-discover-cols", JSON.stringify(next));
  };

  const columns: Column<Asset>[] = [
    { key: "name", header: "Name", cell: (a) => (
      <span className="flex min-w-0 items-center gap-2.5">
        <TypeTile type={a.type} size="sm" />
        <Link href={a.href} onClick={(e) => e.stopPropagation()} className="truncate font-medium hover:text-[var(--accent-text)] hover:underline">{a.name}</Link>{a.certification && <CertifiedMark />}
      </span>) },
    ...COLS.filter((c) => cols.includes(c.key)).map((c): Column<Asset> => ({
      key: c.key, header: c.label, width: c.width, className: "text-[var(--muted)]",
      cell: (a) => {
        switch (c.key) {
          case "location": return <span className="flex min-w-0 items-center gap-1.5"><Database size={13} className="shrink-0" /><span className="truncate">{locationOf(a)}</span></span>;
          case "modified": return <span className="block truncate">{a.updated_at != null ? timeAgo(a.updated_at) : "-"}</span>;
          case "viewed": return <span className="block truncate">{a.last_opened != null ? timeAgo(a.last_opened) : "-"}</span>;
          case "owner": return <span className="flex min-w-0 items-center gap-1.5"><User size={13} className="shrink-0" /><span className="truncate">{a.owner ?? "-"}</span></span>;
          case "tags": return <span className="block truncate" title={a.tags.join(", ")}>{a.tags.length ? a.tags.join(", ") : "-"}</span>;
        }
      },
    })),
  ];

  return (
    <div className="min-w-0 flex-1">
      {header}
      <div className="sticky top-0 z-10 flex min-h-12 items-center justify-between gap-3 bg-[var(--bg)] pb-2">
        <h3 className="flex items-center gap-2 text-[16px] font-semibold leading-6">{resultsTitle(parsed)}{!loading && !error && <Badge tone="info">{total}</Badge>}</h3>
        <div className="flex items-center gap-1">
          <span className="whitespace-nowrap"><FeedbackLink area="Discover" /></span>
          <Menu align="end" items={SORTS.map(([value, label]) => ({ label, onSelect: () => onSort(value), icon: sort === value ? <Check /> : undefined }))}
            trigger={<Button variant="ghost" aria-label="Sort results" iconRight={<ChevronDown />}>{SORTS.find(([v]) => v === sort)?.[1] ?? "Relevance"}</Button>} />
          {view === "list" && (
            <Menu align="end" items={COLS.map((c) => ({ label: c.label, icon: cols.includes(c.key) ? <Check /> : undefined, onSelect: () => toggleCol(c.key) }))}
              trigger={<IconButton label="Choose columns" icon={<Columns3 />} />} />
          )}
          <Menu align="end" items={[{ label: "List", icon: <List />, onSelect: () => onView("list") }, { label: "Detail", icon: <PanelTop />, onSelect: () => onView("detail") }]}
            trigger={<IconButton label={`Result layout: ${view === "list" ? "list" : "detail"}`} icon={view === "list" ? <List /> : <PanelTop />} />} />
        </div>
      </div>
      {error && <div role="alert" className="my-2 rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">{error}</div>}
      {loading && <ResultsSkeleton />}
      {!loading && !error && items.length === 0 && (
        <EmptyState art="search" title="No results found" description="Try a different search term, or remove filters. If an asset was just created, it appears after the next index refresh." />
      )}
      {!loading && items.length > 0 && view === "detail" && (
        <ul className="flex flex-col gap-3 pb-4">
          {items.map((a) => (
            <li key={a.asset_id}>
              <div className={cx("group relative flex gap-3 overflow-hidden rounded-xl border bg-[var(--panel)] p-4 transition-[border-color,box-shadow,background-color] hover:bg-[var(--raised)]",
                selectedId === a.asset_id ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]" : "border-[var(--line)] hover:border-[var(--line-strong)]")}>
                <span aria-hidden className="absolute inset-y-0 left-0 w-0.5" style={{ background: hueColor(TYPE_HUE[a.type] ?? "blue") }} />
                <TypeTile type={a.type} />
                <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                  <div className="flex items-center gap-2">
                    <h4 className="flex min-w-0 items-center gap-1 text-[14px] font-semibold leading-5"><Link href={a.href} className="truncate hover:text-[var(--accent-text)] hover:underline">{a.name}</Link>{a.certification && <CertifiedMark />}</h4>
                    <Badge>{TYPE_SINGULAR[a.type] ?? a.type}</Badge>
                    {a.domain && <span className="inline-flex shrink-0 items-center gap-1.5 text-[12px] text-[var(--muted)]"><span className="size-2 rounded-full" style={{ background: a.domain.color }} />{a.domain.name}</span>}
                  </div>
                  <div className="flex items-center gap-1.5 text-[12px] leading-4 text-[var(--muted)]"><Database size={13} className="shrink-0" /><span className="truncate">{locationOf(a)}</span></div>
                  {a.description && <Markdown text={a.description} className="line-clamp-2 text-[12px] leading-4 text-[var(--muted)]" />}
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] leading-4 text-[var(--muted)]">
                    {a.updated_at != null && <span className="inline-flex items-center gap-1"><Clock size={13} />Modified {timeAgo(a.updated_at)}</span>}
                    {a.last_opened != null && <span className="inline-flex items-center gap-1"><Eye size={13} />Viewed {timeAgo(a.last_opened)}</span>}
                    {a.owner && <span className="inline-flex items-center gap-1"><User size={13} />{a.owner}</span>}
                  </div>
                </div>
                <Button variant="ghost" size="sm" className="shrink-0 self-start text-[var(--link)] opacity-0 focus:opacity-100 group-hover:opacity-100" aria-label={`Preview ${a.name}`} onClick={() => onSelect(a.asset_id)}>Preview</Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {!loading && items.length > 0 && view === "list" && (
        <Table columns={columns} rows={items} rowKey={(a) => a.asset_id} selectedKey={selectedId} onRowClick={(a) => onSelect(a.asset_id)} className="pb-4" />
      )}
      <div ref={sentinel} className="flex h-8 items-center justify-center">{more && <Spinner />}</div>
    </div>
  );
}
