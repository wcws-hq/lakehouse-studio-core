// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { ArrowUpRight, Check, RefreshCw, Table2 } from "lucide-react";
import { Badge, Button, Skeleton, cx, hueColor } from "@/components/shell";
import { installKey, listingHref, providerHref, type Listing, type ProviderEntry } from "./catalog";
import { ErrorNote, Mark, hueOf } from "./shared";
import { useMarketplace } from "./MarketplaceData";

export const GRID = "grid grid-cols-[repeat(auto-fill,minmax(250px,1fr))] gap-4";

/** What failed to load, one line each, with one button that fetches it again. Renders nothing when everything loaded. */
export function LoadErrors({ className }: { className?: string }) {
  const { errors, retry } = useMarketplace();
  if (errors.length === 0) return null;
  return (
    <div className={cx("space-y-2", className)}>
      {errors.map((e) => <ErrorNote key={e}>{e}</ErrorNote>)}
      <Button size="sm" icon={<RefreshCw />} onClick={retry}>Try again</Button>
    </div>
  );
}

const CARD = "relative overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)] transition-[border-color,box-shadow,transform] duration-200 group-hover:-translate-y-0.5 group-hover:border-[var(--accent-line)] group-hover:shadow-[var(--glow-soft)]";
const LINK = "group block rounded-lg outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus)]";

/** Hairline of the provider's hue along the top edge of a card. */
function HueEdge({ name }: { name: string }) {
  return <span aria-hidden className="absolute inset-x-0 top-0 h-px opacity-70" style={{ background: `linear-gradient(90deg, transparent, ${hueColor(hueOf(name))}, transparent)` }} />;
}

/** What a product costs: open datasets are free, tables of a provider are shared with you. */
export function KindBadge({ kind }: { kind: Listing["kind"] }) {
  return kind === "open" ? <Badge tone="ok">Free</Badge> : <Badge tone="violet">Shared</Badge>;
}

const FORMAT_TONE = { parquet: "violet", csv: "cyan", json: "warn", delta: "info" } as const;

export function FormatBadge({ format }: { format: string }) {
  return <Badge tone={FORMAT_TONE[format as keyof typeof FORMAT_TONE] ?? "neutral"} className="uppercase">{format}</Badge>;
}

/** Listing tile: provider and price row, title, three lines of description, then what is installed and the file format. */
export function ListingCard({ listing }: { listing: Listing }) {
  const { installedByKey } = useMarketplace();
  const installed = installedByKey.has(installKey(listing));
  return (
    <Link href={listingHref(listing.id)} className={LINK}>
      <div className={cx(CARD, "flex h-[216px] flex-col p-4")}>
        <HueEdge name={listing.providerName} />
        <div className="flex h-6 items-center gap-2">
          <Mark name={listing.providerName} size={22} />
          <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--muted)]">{listing.providerName}</span>
          <KindBadge kind={listing.kind} />
        </div>
        <h4 className="mt-3 line-clamp-2 text-[15px] font-semibold leading-5">{listing.title}</h4>
        <p className="mt-1.5 line-clamp-3 text-[13px] leading-5 text-[var(--muted)]">{listing.description}</p>
        <div className="mt-auto flex h-5 items-center gap-1.5">
          <span title="Tables" className="flex h-5 w-6 items-center justify-center rounded-md bg-[var(--accent-bg)] text-[var(--accent-text)]"><Table2 size={14} /></span>
          {installed && <Badge tone="ok" icon={<Check />}>Installed</Badge>}
          <span className="ml-auto"><FormatBadge format={listing.format} /></span>
        </div>
      </div>
    </Link>
  );
}

/** Provider tile. `compact` is the short featured variant, otherwise the directory variant with an about text. */
export function ProviderCard({ entry, compact }: { entry: ProviderEntry; compact?: boolean }) {
  return (
    <Link href={providerHref(entry.id)} className={LINK}>
      <div className={cx(CARD, "flex flex-col items-center p-4 text-center", compact ? "h-[120px] justify-center gap-3" : "h-[212px] gap-3")}>
        <HueEdge name={entry.name} />
        <Mark name={entry.name} size={compact ? 36 : 44} className="rounded-lg" />
        <div className={cx("max-w-full", compact ? "text-[14px] font-semibold leading-5" : "text-[13px] font-semibold leading-5")}>
          <span className="line-clamp-2">{entry.name}</span>
        </div>
        {!compact && <p className="line-clamp-4 text-left text-[13px] leading-5 text-[var(--muted)]">{entry.about}</p>}
        <ArrowUpRight size={14} aria-hidden className="absolute right-3 top-3 text-[var(--faint)] opacity-0 transition-opacity group-hover:opacity-100" />
      </div>
    </Link>
  );
}

/** Placeholder tiles while the catalog loads; render them inside a GRID. */
export function CardSkeletons({ count, height }: { count: number; height: number }) {
  return Array.from({ length: count }, (_, i) => (
    <div key={i} style={{ height }} className="rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4">
      <div className="flex items-center gap-2"><Skeleton className="size-[22px]" /><Skeleton className="h-3 w-24" /></div>
      <Skeleton className="mt-4 h-4 w-3/4" />
      <Skeleton className="mt-3 h-3 w-full" />
      <Skeleton className="mt-2 h-3 w-full" />
      <Skeleton className="mt-2 h-3 w-1/2" />
    </div>
  ));
}
