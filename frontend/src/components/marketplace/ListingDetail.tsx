// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { useState, type ReactNode } from "react";
import { Check, Database, Download, ExternalLink, RefreshCw, Share2, Table2 } from "lucide-react";
import { Badge, Button, EmptyState, Skeleton, Tabs, cx } from "@/components/shell";
import { ListingCard, FormatBadge, GRID, KindBadge, LoadErrors } from "./Cards";
import GetDataDialog from "./GetDataDialog";
import { PageFrame } from "./Header";
import { useMarketplace } from "./MarketplaceData";
import { installKey, parseShareListingId, providerHref, type Listing } from "./catalog";
import { API_BASE, ErrorNote, Mark, SampleGrid, SchemaGrid, useLoad } from "./shared";
import { catalogHref, localName, type ColumnInfo, type OpenDataset, type Preview, type TableDetail } from "./types";

type TabId = "overview" | "sample" | "schema";
type Detail = { columns: ColumnInfo[]; preview: Preview; description: string | null };

const LINK = "inline-flex items-center gap-1 text-[var(--link)] hover:underline";

function ExternalA({ href, children }: { href: string; children: ReactNode }) {
  return <a href={href} target="_blank" rel="noreferrer" className={LINK}>{children}<ExternalLink size={12} /></a>;
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[100px_minmax(0,1fr)] gap-x-2 text-[13px] leading-5">
      <dt className="text-[var(--muted)]">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

function Card({ title, children, className }: { title: string; children: ReactNode; className?: string }) {
  return (
    <section className={cx("rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4", className)}>
      <h4 className="mb-2 text-[12px] font-semibold uppercase tracking-[0.06em] text-[var(--muted)]">{title}</h4>
      {children}
    </section>
  );
}

function useDetail(listing: Listing | null) {
  const ds = listing?.dataset ?? null;
  const sh = listing?.shared ?? null;
  const dsPath = ds ? `${API_BASE}/datasets/${ds.id}/preview` : null;
  const shPath = sh ? `${API_BASE}/providers/${sh.providerId}/table?${new URLSearchParams({ share: sh.share, schema: sh.schema, table: sh.table })}` : null;
  const a = useLoad<{ columns: ColumnInfo[]; preview: Preview }>(dsPath);
  const b = useLoad<TableDetail>(shPath);
  const data: Detail | null = a.data ? { ...a.data, description: null } : b.data ? { columns: b.data.columns, preview: b.data.preview, description: b.data.description } : null;
  return { data, error: a.error ?? b.error, reload: () => { a.reload(); b.reload(); } };
}

function Overview({ listing, detail }: { listing: Listing; detail: Detail | null }) {
  const d = listing.dataset;
  const s = listing.shared;
  return (
    <div className="space-y-4 text-[13px] leading-5">
      <p>{d ? d.description : detail?.description ?? listing.description}</p>
      {d ? (
        <>
          <Card title="Included table">
            <div className="flex flex-wrap items-center gap-2">
              <Table2 size={16} className="text-[var(--accent-text)]" />
              <span className="mono text-[13px] font-semibold">{d.default_table}</span>
              <FormatBadge format={d.format} />
              <Badge>{d.size}</Badge>
              <Badge>{d.rows.toLocaleString()} rows</Badge>
            </div>
            <p className="mt-2 text-[var(--muted)]">Read straight from its source with DuckDB, then copied into a table in your warehouse.</p>
          </Card>
          <Card title="Data sources">
            <p>The data in this product comes from <strong>{d.source}</strong>.</p>
            <dl className="mt-3 space-y-2">
              <Row label="Source page"><ExternalA href={d.page}>{d.page.replace(/^https?:\/\//, "")}</ExternalA></Row>
              <Row label="Source data"><ExternalA href={d.url}>Data link</ExternalA></Row>
              <Row label="License">{d.license ?? "See the source page"}</Row>
            </dl>
          </Card>
        </>
      ) : (
        <Card title="Included table">
          <div className="flex flex-wrap items-center gap-2">
            <Table2 size={16} className="text-[var(--accent-text)]" />
            <span className="mono break-all text-[13px] font-semibold">{s!.share}.{s!.schema}.{s!.table}</span>
            <FormatBadge format="delta" />
            {detail && <Badge>{detail.columns.length} columns</Badge>}
          </div>
          <p className="mt-2 text-[var(--muted)]">A Delta table, read over the Delta Sharing protocol, then copied into a table in your warehouse.</p>
        </Card>
      )}
    </div>
  );
}

export default function ListingDetail({ id }: { id: string }) {
  const { listings, providers, installedByKey, loading, errors, reloadInstalled } = useMarketplace();
  const listing = listings.find((l) => l.id === id) ?? null;
  const detail = useDetail(listing);
  const [tab, setTab] = useState<TabId>("overview");
  const [getting, setGetting] = useState(false);
  const canChange = useCanChange();

  if (!listing) {
    return (
      <PageFrame trail={[{ label: "Data product" }]} icon={<Database />} title="Data product">
        {loading ? (
          <div role="status" aria-label="Loading data product" className="space-y-3 py-4"><Skeleton className="h-4 w-1/3" /><Skeleton className="h-3 w-2/3" /><Skeleton className="h-3 w-1/2" /></div>
        ) : errors.length > 0 ? (
          <LoadErrors />
        ) : (
          <EmptyState art="search" title="This data product was not found"
            description={parseShareListingId(id) ? "Its provider may have been removed, or the share no longer lists this table." : "It is not part of the open dataset catalog."}
            action={<Button variant="primary" href="/marketplace">Back to the marketplace</Button>} />
        )}
      </PageFrame>
    );
  }

  const provider = providers.find((p) => p.id === listing.providerId) ?? null;
  const installs = installedByKey.get(installKey(listing)) ?? [];
  const more = listings.filter((l) => l.providerId === listing.providerId && l.id !== listing.id);
  const d: OpenDataset | null = listing.dataset;
  const sh = listing.shared;

  const dialog = getting && (d ? (
    <GetDataDialog title="Get data" subject={d.name} installPath={`${API_BASE}/datasets/${d.id}/install`}
      defaultTable={d.default_table} defaultLimit={d.default_limit} onClose={() => setGetting(false)} onDone={reloadInstalled}
      terms={<>By clicking &quot;Get data&quot;, you agree that your access to and use of this data is governed by its license ({d.license ?? "see the source page"}) and the terms of {listing.providerName}. The data is read from its public source and copied into your warehouse.</>} />
  ) : sh && (
    <GetDataDialog title="Get data" subject={`${sh.share}.${sh.schema}.${sh.table}`} installPath={`${API_BASE}/providers/${sh.providerId}/install`}
      defaultTable={localName(sh.table)} defaultLimit={null} extra={{ share: sh.share, schema: sh.schema, table: sh.table }}
      onClose={() => setGetting(false)} onDone={reloadInstalled}
      terms={<>By clicking &quot;Get data&quot;, you agree that your use of this table is governed by the terms set by {listing.providerName}. The rows are downloaded over Delta Sharing and copied into your warehouse.</>} />
  ));

  return (
    <PageFrame trail={[{ label: listing.title }]} icon={d ? <Database /> : <Share2 />} iconHue={d ? "cyan" : "violet"} title={listing.title}
      description={(
        <span className="flex flex-wrap items-center gap-2">
          <Link href={providerHref(listing.providerId)} className="inline-flex items-center gap-1.5 font-medium text-[var(--text)] hover:text-[var(--accent-text)]">
            <Mark name={listing.providerName} size={20} />{listing.providerName}
          </Link>
          <KindBadge kind={listing.kind} />
          <FormatBadge format={listing.format} />
          {installs.length > 0 && <Badge tone="ok" icon={<Check />}>Installed</Badge>}
        </span>
      )}
      actions={<Button variant="primary" icon={<Download />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => setGetting(true)}>Get data</Button>}>
      <div className="grid grid-cols-[minmax(0,1fr)_300px] gap-x-8 gap-y-6 max-lg:grid-cols-1">
        <div className="min-w-0">
          <Tabs value={tab} onChange={setTab} tabs={[{ value: "overview", label: "Overview" }, { value: "sample", label: "Sample data" }, { value: "schema", label: "Schema" }]} className="mb-4" />
          {installs.length > 0 && (
            <div className="mb-4 flex items-start gap-2 rounded-lg border border-[var(--accent-4-line)] bg-[var(--ok-bg)] px-3 py-2.5">
              <Check size={16} className="mt-0.5 shrink-0 text-[var(--ok)]" />
              <span>
                Installed in your warehouse as{" "}
                {installs.map((i, n) => (
                  <span key={i.id}>{n > 0 && ", "}<Link className="mono text-[12px] font-semibold text-[var(--link)] hover:underline" href={catalogHref(i.catalog, i.local_schema, i.local_table)}>{i.local_schema}.{i.local_table}</Link></span>
                ))}.
              </span>
            </div>
          )}
          {tab === "overview" && <Overview listing={listing} detail={detail.data} />}
          {tab !== "overview" && detail.error && (
            <div className="space-y-2">
              <ErrorNote>{detail.error}</ErrorNote>
              <Button size="sm" icon={<RefreshCw />} onClick={detail.reload}>Try again</Button>
            </div>
          )}
          {tab !== "overview" && !detail.data && !detail.error && (
            <div role="status" className="space-y-2 py-4">
              <p className="text-[var(--muted)]">{d ? "Reading the first rows over HTTP with DuckDB..." : "Reading the table from the provider..."}</p>
              {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-6 w-full" />)}
            </div>
          )}
          {tab === "sample" && detail.data && <SampleGrid data={detail.data.preview} />}
          {tab === "schema" && detail.data && <SchemaGrid columns={detail.data.columns} />}
        </div>
        <aside className="space-y-4 text-[13px] leading-5">
          <Card title="Details">
            <dl className="space-y-2">
              <Row label="Format"><span className="uppercase">{listing.format}</span></Row>
              {d && <Row label="Size">{d.size}</Row>}
              {d && <Row label="Rows">{d.rows.toLocaleString()}</Row>}
              <Row label="Pricing">Free</Row>
              <Row label="Access">Instantly available</Row>
              {listing.categories.length > 0 && (
                <Row label="Categories">
                  {listing.categories.map((c, n) => (
                    <span key={c}>{n > 0 && ", "}<Link className="text-[var(--link)] hover:underline" href={`/marketplace?category=${encodeURIComponent(c)}`}>{c}</Link></span>
                  ))}
                </Row>
              )}
              <Row label="Visibility">{listing.kind === "open" ? "Public" : "Private"}</Row>
            </dl>
          </Card>
          <Card title="About this provider">
            <div className="mb-2 flex items-center gap-2 font-semibold"><Mark name={listing.providerName} size={28} />{listing.providerName}</div>
            {provider && <p className="mb-2 text-[var(--muted)]">{provider.about}</p>}
            {provider?.website && <div><ExternalA href={provider.website}>Website</ExternalA></div>}
          </Card>
          {d && (
            <Card title="Product links">
              <div className="space-y-2">
                <div><ExternalA href={d.page}>Source page</ExternalA></div>
                <div><ExternalA href={d.url}>Data file</ExternalA></div>
              </div>
            </Card>
          )}
        </aside>
      </div>
      {more.length > 0 && (
        <section className="mt-8 border-t border-[var(--divider)] pt-5">
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-[16px] font-semibold leading-6">More from {listing.providerName}</h3>
            <Link href={providerHref(listing.providerId)} className={LINK}>View all</Link>
          </div>
          <div className={GRID}>{more.slice(0, 4).map((l) => <ListingCard key={l.id} listing={l} />)}</div>
        </section>
      )}
      {dialog}
    </PageFrame>
  );
}
