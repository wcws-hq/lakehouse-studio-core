// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useMemo, useState, type ReactNode } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ArrowRight, Building2, ChevronDown, ChevronRight, Database, Gift, Share2, Tag } from "lucide-react";
import { Badge, Button, EmptyState, IconTile, Menu, Page, hueBg, hueColor, hueLine, type Hue } from "@/components/shell";
import AddProviderDialog from "./AddProviderDialog";
import { CardSkeletons, GRID, ListingCard, LoadErrors, ProviderCard } from "./Cards";
import { FilterBar, FilterPanel, type Patch } from "./FilterBar";
import { MarketHeader, PROVIDERS_HREF } from "./Header";
import { useMarketplace } from "./MarketplaceData";
import { applyFilters, filtersQuery, isFiltering, parseFilters, providerHref, type Filters, type Listing, type ProviderEntry } from "./catalog";
import { Mark, useCanConnectProvider } from "./shared";

const SORTS = [
  { value: "relevance", label: "Relevance" },
  { value: "title", label: "Title (A to Z)" },
  { value: "provider", label: "Provider (A to Z)" },
] as const;

function SectionHeading({ title, href, linkLabel = "View all", icon, hue }: { title: string; href?: string; linkLabel?: string; icon: ReactNode; hue: Hue }) {
  return (
    <div className="mb-3 flex h-8 items-center gap-2.5">
      <IconTile icon={icon} hue={hue} size="sm" />
      <h3 className="text-[16px] font-semibold leading-6">{title}</h3>
      {href && <Link href={href} className="ml-auto inline-flex items-center gap-0.5 text-[13px] leading-[18px] text-[var(--link)] hover:underline">{linkLabel}<ChevronRight size={14} /></Link>}
    </div>
  );
}

/** A figure on a tinted card, for the hero mosaic. */
function Stat({ value, label, icon, hue }: { value: number; label: string; icon: ReactNode; hue: Hue }) {
  return (
    <div className="relative flex h-[104px] flex-col justify-end overflow-hidden rounded-lg border p-4" style={{ background: hueBg(hue), borderColor: hueLine(hue) }}>
      <span aria-hidden className="absolute right-3 top-3 [&_svg]:size-5" style={{ color: hueColor(hue) }}>{icon}</span>
      <div className="tnum text-[30px] font-semibold leading-8 tracking-[-0.02em]" style={{ color: hueColor(hue) }}>{value.toLocaleString()}</div>
      <div className="mt-0.5 text-[12px] leading-4 text-[var(--muted)]">{label}</div>
    </div>
  );
}

function Hero({ openCount, shareCount, tiles, onConnect }: { openCount: number; shareCount: number; tiles: ProviderEntry[]; onConnect?: () => void }) {
  return (
    <section className="ls-aurora relative mb-4 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-8 py-9 max-md:px-5">
      <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,430px)] items-center gap-10 max-xl:grid-cols-1">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="info" dot>Open data</Badge>
            <Badge tone="violet">Datasets and shared tables</Badge>
          </div>
          <h2 className="mt-4 text-[30px] font-semibold leading-[36px] tracking-[-0.025em]">
            Public data and shared tables.<br />Copied into <span className="ls-gradient-text">your warehouse</span>.
          </h2>
          <p className="mt-3 max-w-[540px] leading-5 text-[var(--muted)]">
            Browse open datasets and tables shared over Delta Sharing, preview the rows, and copy what you need into a table you can query with SQL.
          </p>
          <div className="mt-5 flex flex-wrap gap-2">
            <Button variant="primary" href="/marketplace?source=open" iconRight={<ArrowRight />}>Explore open datasets</Button>
            {onConnect && <Button onClick={onConnect} icon={<Share2 />}>Connect a provider</Button>}
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3 max-xl:hidden">
          <Stat value={openCount} label="open datasets, ready to query" icon={<Database />} hue="blue" />
          <Stat value={shareCount} label={shareCount === 0 ? "tables shared with you" : "tables shared by your providers"} icon={<Share2 />} hue="violet" />
          {tiles.slice(0, 4).map((p) => (
            <Link key={p.id} href={providerHref(p.id)}
              className="flex h-14 items-center gap-2.5 rounded-lg border border-[var(--line)] bg-[var(--panel)] px-3 transition-[border-color,box-shadow] hover:border-[var(--accent-line)] hover:shadow-[var(--glow-soft)]">
              <Mark name={p.name} size={28} />
              <span className="line-clamp-2 min-w-0 text-[13px] font-semibold leading-4">{p.name}</span>
            </Link>
          ))}
        </div>
      </div>
    </section>
  );
}

export default function HomePage() {
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const filters = useMemo(() => parseFilters(new URLSearchParams(sp.toString())), [sp]);
  const { listings, providers, installedByKey, loading, providerAdded } = useMarketplace();
  const [connecting, setConnecting] = useState(false);
  const canConnect = useCanConnectProvider();

  const patch: Patch = (p) => router.replace(`${pathname}${filtersQuery({ ...filters, ...p })}`, { scroll: false });
  const reset = () => router.replace(pathname, { scroll: false });

  const keys = useMemo(() => new Set(installedByKey.keys()), [installedByKey]);
  const counts = useMemo(() => {
    const m = new Map<string, number>();
    for (const l of listings) m.set(l.providerId, (m.get(l.providerId) ?? 0) + 1);
    return m;
  }, [listings]);
  const ranked = useMemo(() => providers.filter((p) => counts.has(p.id) || p.kind === "share")
    .sort((a, b) => (b.kind === "share" ? 1 : 0) - (a.kind === "share" ? 1 : 0) || (counts.get(b.id) ?? 0) - (counts.get(a.id) ?? 0) || a.name.localeCompare(b.name)), [providers, counts]);
  const categories = useMemo(() => {
    const m = new Map<string, number>();
    for (const l of listings) for (const c of l.categories) m.set(c, (m.get(c) ?? 0) + 1);
    return [...m.entries()].map(([name, count]) => ({ name, count })).sort((a, b) => a.name.localeCompare(b.name));
  }, [listings]);
  const filtering = isFiltering(filters);
  const results = useMemo(() => applyFilters(listings, filters, keys), [listings, filters, keys]);
  const openListings = listings.filter((l) => l.kind === "open");
  const shared = listings.filter((l) => l.kind === "share");
  const topCategories = [...categories].filter((c) => c.count >= 2).sort((a, b) => b.count - a.count || a.name.localeCompare(b.name)).slice(0, 3);

  let content: ReactNode;
  if (loading && listings.length === 0) {
    content = <div role="status" aria-label="Loading data products" className={GRID}><CardSkeletons count={8} height={216} /></div>;
  } else if (filtering) {
    content = <Results filters={filters} total={results.length} patch={patch} reset={reset} listings={results} />;
  } else {
    content = (
      <div className="space-y-9 pb-12">
        <section>
          <SectionHeading title="Featured providers" href={PROVIDERS_HREF} linkLabel="View all providers" icon={<Building2 />} hue="cyan" />
          <div className="grid grid-cols-[repeat(auto-fill,minmax(250px,1fr))] gap-4 [&>*]:max-w-[320px]">
            {ranked.slice(0, 4).map((p) => <ProviderCard key={p.id} entry={p} compact />)}
          </div>
        </section>
        <section>
          <SectionHeading title="Free and instantly available" href="/marketplace?source=open" icon={<Gift />} hue="emerald" />
          <div className={GRID}>{openListings.slice(0, 5).map((l) => <ListingCard key={l.id} listing={l} />)}</div>
        </section>
        <section>
          <SectionHeading title="Shared with you" href={shared.length ? "/marketplace?source=share" : undefined} icon={<Share2 />} hue="violet" />
          {shared.length > 0 ? (
            <div className={GRID}>{shared.slice(0, 5).map((l) => <ListingCard key={l.id} listing={l} />)}</div>
          ) : (
            <div className="rounded-lg border border-dashed border-[var(--line-strong)] bg-[var(--surface-1)]">
              <EmptyState compact art="data" title="No tables shared with you yet"
                description={canConnect ? "Connect a Delta Sharing provider and the tables it shares appear here." : "Tables a Delta Sharing provider shares appear here once an administrator or editor connects one."}
                action={canConnect ? <Button variant="primary" onClick={() => setConnecting(true)}>Connect a provider</Button> : undefined} />
            </div>
          )}
        </section>
        {topCategories.map((c, i) => (
          <section key={c.name}>
            <SectionHeading title={c.name} href={`/marketplace?category=${encodeURIComponent(c.name)}`} icon={<Tag />} hue={(["amber", "rose", "blue"] as const)[i % 3]} />
            <div className={GRID}>{listings.filter((l) => l.categories.includes(c.name)).slice(0, 5).map((l) => <ListingCard key={l.id} listing={l} />)}</div>
          </section>
        ))}
      </div>
    );
  }

  return (
    <Page>
      <MarketHeader />
      {!filtering && <Hero openCount={openListings.length} shareCount={shared.length} tiles={ranked.slice(0, 4)} onConnect={canConnect ? () => setConnecting(true) : undefined} />}
      <FilterBar filters={filters} patch={patch} reset={reset} categories={categories} />
      <div className="pt-4">
        <LoadErrors className="mb-4" />
        <div className="flex items-start gap-4">
          {filters.panel && <FilterPanel filters={filters} patch={patch} listings={listings} providers={providers} />}
          <div className="min-w-0 flex-1">{content}</div>
        </div>
      </div>
      {connecting && (
        <AddProviderDialog onClose={() => setConnecting(false)}
          onAdded={(p) => { setConnecting(false); providerAdded(p); router.push(providerHref(p.id)); }} />
      )}
    </Page>
  );
}

function Results({ filters, total, listings, patch, reset }: { filters: Filters; total: number; listings: Listing[]; patch: Patch; reset: () => void }) {
  const sort = SORTS.find((s) => s.value === filters.sort) ?? SORTS[0];
  return (
    <div className="pb-12">
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <h2 className="text-[16px] font-semibold leading-6">Data products</h2>
          <Badge tone="info">{total} {total === 1 ? "result" : "results"}</Badge>
          {filters.q.trim() && <span className="min-w-0 truncate text-[var(--muted)]">for &quot;{filters.q.trim()}&quot;</span>}
        </div>
        <Menu align="end" items={SORTS.map((s) => ({ label: s.label, onSelect: () => patch({ sort: s.value }) }))}
          trigger={<Button iconRight={<ChevronDown className="text-[var(--muted)]" />}>Sort: {sort.label}</Button>} />
      </div>
      <div className="mt-4">
        {total === 0 ? (
          <EmptyState art="search" title="No data products match" description="Try a different keyword or remove some filters."
            action={<Button onClick={reset}>Reset filters</Button>} />
        ) : (
          <div className={GRID}>{listings.map((l) => <ListingCard key={l.id} listing={l} />)}</div>
        )}
      </div>
    </div>
  );
}
