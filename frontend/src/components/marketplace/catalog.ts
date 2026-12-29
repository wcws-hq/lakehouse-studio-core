// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Installed, OpenDataset, Provider, Publisher, SharedTable } from "./types";

/** One product in the marketplace: an open dataset, or a table shared by a Delta Sharing provider. */
export type Listing = {
  id: string;
  kind: "open" | "share";
  title: string;
  description: string;
  providerId: string;
  providerName: string;
  categories: string[];
  /** File format of an open dataset. Shared tables are always Delta. */
  format: string;
  dataset: OpenDataset | null;
  shared: { providerId: string; share: string; schema: string; table: string } | null;
};

/** An organization that publishes listings: a dataset publisher, or a connected Delta Sharing provider. */
export type ProviderEntry = {
  id: string;
  kind: "open" | "share";
  name: string;
  about: string;
  website: string | null;
  endpoint: string | null;
  provider: Provider | null;
};


export const SOURCES = [
  { value: "open", label: "Open datasets" },
  { value: "share", label: "Shared by providers" },
] as const;


export const listingHref = (id: string) => `/marketplace/consumer/listings/${id}`;
export const providerHref = (id: string) => `/marketplace/consumer/providers/${id}/details`;

const hex = (s: string) => [...new TextEncoder().encode(s)].map((b) => b.toString(16).padStart(2, "0")).join("");
const unhex = (h: string) => new TextDecoder().decode(Uint8Array.from(h.match(/../g) ?? [], (b) => parseInt(b, 16)));

function shareListingId(providerId: string, t: SharedTable): string {
  return ["share", providerId, hex(t.share), hex(t.schema), hex(t.name)].join(".");
}

export function parseShareListingId(id: string): { providerId: string; share: string; schema: string; table: string } | null {
  const parts = id.split(".");
  if (parts.length !== 5 || parts[0] !== "share") return null;
  return { providerId: parts[1], share: unhex(parts[2]), schema: unhex(parts[3]), table: unhex(parts[4]) };
}

export function datasetListing(d: OpenDataset, publisher: Publisher | undefined): Listing {
  return {
    id: `open-${d.id}`, kind: "open", title: d.name, description: d.description,
    providerId: `open-${d.publisher}`, providerName: publisher?.name ?? d.source,
    categories: d.categories, format: d.format, dataset: d, shared: null,
  };
}

export function sharedListing(provider: Provider, t: SharedTable): Listing {
  return {
    id: shareListingId(provider.id, t), kind: "share", title: t.name,
    description: `Delta Sharing table ${t.share}.${t.schema}.${t.name}, shared by ${provider.name}.`,
    providerId: provider.id, providerName: provider.name, categories: [], format: "delta", dataset: null,
    shared: { providerId: provider.id, share: t.share, schema: t.schema, table: t.name },
  };
}

export function publisherEntry(p: Publisher): ProviderEntry {
  return { id: `open-${p.id}`, kind: "open", name: p.name, about: p.about, website: p.website, endpoint: null, provider: null };
}

export function shareProviderEntry(p: Provider): ProviderEntry {
  return {
    id: p.id, kind: "share", name: p.name, endpoint: p.endpoint, provider: p, website: null,
    about: p.endpoint.startsWith("local://")
      ? "Preview and install a sample products table. The data stays on this server."
      : `Shares live tables over the open Delta Sharing protocol at ${p.endpoint}. Added ${new Date(p.created_at).toLocaleDateString()}.`,
  };
}

/** Key that ties a listing to rows of the installed list. */
export function installKey(l: Listing): string {
  return l.dataset ? `open:${l.dataset.id}` : `share:${l.shared!.providerId}:${l.shared!.share}.${l.shared!.schema}.${l.shared!.table}`;
}

export function installedKey(i: Installed): string {
  return i.kind === "open_dataset" ? `open:${i.source}` : `share:${i.provider_id}:${i.source}`;
}

type SortKey = "relevance" | "title" | "provider";

export type Filters = {
  q: string;
  source: string[];
  category: string[];
  provider: string[];
  format: string[];
  installed: boolean;
  sort: SortKey;
  panel: boolean;
};

const list = (v: string | null) => (v ? v.split(",").filter(Boolean) : []);

export function parseFilters(sp: URLSearchParams): Filters {
  const sort = sp.get("sort");
  return {
    q: sp.get("q") ?? "", source: list(sp.get("source")), category: list(sp.get("category")), provider: list(sp.get("provider")),
    format: list(sp.get("format")), installed: sp.get("installed") === "1", panel: sp.get("panel") === "1",
    sort: sort === "title" || sort === "provider" ? sort : "relevance",
  };
}

export function filtersQuery(f: Filters): string {
  const sp = new URLSearchParams();
  if (f.q.trim()) sp.set("q", f.q.trim());
  for (const k of ["source", "category", "provider", "format"] as const) if (f[k].length) sp.set(k, f[k].join(","));
  if (f.installed) sp.set("installed", "1");
  if (f.sort !== "relevance") sp.set("sort", f.sort);
  if (f.panel) sp.set("panel", "1");
  const s = sp.toString();
  return s ? `?${s}` : "";
}

/** True when anything narrows the catalog, so the home page switches to the results view. */
export function isFiltering(f: Filters): boolean {
  return !!f.q.trim() || f.source.length > 0 || f.category.length > 0 || f.provider.length > 0 || f.format.length > 0 || f.installed;
}

function relevance(l: Listing, tokens: string[]): number {
  const fields: [string, number][] = [[l.title.toLowerCase(), 4], [l.providerName.toLowerCase(), 3], [l.categories.join(" ").toLowerCase(), 2], [l.description.toLowerCase(), 1]];
  let score = 0;
  for (const t of tokens) {
    let hit = 0;
    for (const [text, w] of fields) if (text.includes(t)) hit = Math.max(hit, w);
    if (!hit) return 0;
    score += hit;
  }
  return score;
}

export function applyFilters(all: Listing[], f: Filters, installedKeys: Set<string>): Listing[] {
  const tokens = f.q.toLowerCase().split(/\s+/).filter(Boolean);
  const scored = all
    .filter((l) => (!f.source.length || f.source.includes(l.kind))
      && (!f.category.length || l.categories.some((c) => f.category.includes(c)))
      && (!f.provider.length || f.provider.includes(l.providerId))
      && (!f.format.length || f.format.includes(l.format))
      && (!f.installed || installedKeys.has(installKey(l))))
    .map((l) => ({ l, score: tokens.length ? relevance(l, tokens) : 1 }))
    .filter((x) => x.score > 0);
  if (f.sort === "title") scored.sort((a, b) => a.l.title.localeCompare(b.l.title));
  else if (f.sort === "provider") scored.sort((a, b) => a.l.providerName.localeCompare(b.l.providerName) || a.l.title.localeCompare(b.l.title));
  else scored.sort((a, b) => b.score - a.score || a.l.title.localeCompare(b.l.title));
  return scored.map((x) => x.l);
}
