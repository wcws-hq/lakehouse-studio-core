// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { MapSpec } from "../spec";

/**
 * Built-in map geometry: Natural Earth (public domain) simplified by frontend/scripts/build_geo.py and shipped in this folder.
 * Each file is a separate lazy chunk, so the main bundle does not grow, and nothing is fetched from another origin.
 */

type Geometry = MapSpec["geometry"];

export type GeoIndex = {
  /** Name the geometry is registered under in ECharts. */
  mapName: string;
  geometry: Geometry;
  /** Width over height of the drawn geometry (with ECharts' default aspect scale), used to fit it into a tile without stretching it. */
  aspect: number;
  /** Region name (the feature name ECharts matches data against) by normalized key. */
  lookup: Map<string, string>;
};

type WorldProps = { name: string; a2: string; a3: string; alias: string[] };
type StateProps = { name: string; usps: string };
type Collection<P> = { features: { properties: P }[] };

/** Same rules as `normalize` in frontend/scripts/build_geo.py: accents and case do not matter, punctuation is a space, a leading "the" is dropped. */
export function normalizeKey(s: string): string {
  const plain = s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/&/g, " and ");
  return plain.replace(/[^a-z0-9]+/g, " ").trim().replace(/^the /, "");
}

/** Measured from the shipped files: the bounding box of the countries, and of the 48 states with Alaska and Hawaii in their insets, times ECharts' 0.75 aspect scale. */
const ASPECT: Record<Geometry, number> = { world: 1.94, "us-states": 1.58 };

const US_EXTRA: [string, string][] = [["washington dc", "District of Columbia"], ["washington d c", "District of Columbia"], ["dc", "District of Columbia"]];

/** Alaska and Hawaii are drawn as insets below the mainland, in longitude and latitude units. */
const US_INSETS = { Alaska: { left: -131, top: 25, width: 15 }, Hawaii: { left: -110, top: 28, width: 5 } };

function buildIndex(geometry: Geometry, json: unknown): GeoIndex {
  const lookup = new Map<string, string>();
  const put = (key: string, name: string) => {
    const k = normalizeKey(key);
    if (k !== "") lookup.set(k, name);
  };
  if (geometry === "world") {
    const feats = (json as Collection<WorldProps>).features;
    for (const f of feats) for (const n of [f.properties.name, ...f.properties.alias]) put(n, f.properties.name);
    for (const f of feats) {
      put(f.properties.a2, f.properties.name);
      put(f.properties.a3, f.properties.name);
    }
  } else {
    const feats = (json as Collection<StateProps>).features;
    for (const f of feats) {
      put(f.properties.name, f.properties.name);
      put(f.properties.usps, f.properties.name);
    }
    for (const [k, name] of US_EXTRA) put(k, name);
  }
  return { mapName: `ls-${geometry}`, geometry, aspect: ASPECT[geometry], lookup };
}

const loaded = new Map<Geometry, Promise<GeoIndex>>();

/** Registers the geometry with ECharts (once) and resolves with its key index. A failed load is forgotten so Retry can try again. */
export function loadGeo(geometry: Geometry): Promise<GeoIndex> {
  const hit = loaded.get(geometry);
  if (hit) return hit;
  const p = (async () => {
    const [{ echarts }, mod] = await Promise.all([import("../echarts-setup"), geometry === "world" ? import("./world.json") : import("./us-states.json")]);
    const json = mod.default;
    const index = buildIndex(geometry, json);
    echarts.registerMap(index.mapName, json as never, geometry === "us-states" ? US_INSETS : undefined);
    return index;
  })();
  loaded.set(geometry, p);
  p.catch(() => loaded.delete(geometry));
  return p;
}

/** Resolves one key from a query result: a code, a name or an alias. Null when the geometry has no such region. */
export function resolveRegion(index: GeoIndex, key: string): string | null {
  const k = normalizeKey(key);
  const hit = index.lookup.get(k);
  if (hit) return hit;
  if (index.geometry === "us-states") {
    const m = /^us ([a-z]{2})$/.exec(k); // ISO 3166-2 code such as US-CA
    if (m) return index.lookup.get(m[1]) ?? null;
  }
  return null;
}

export type MapPlacement = {
  /** One entry per region on the map; values of keys that resolve to the same region are added. */
  regions: { name: string; value: number | null }[];
  /** Keys (or point labels) that could not be placed. */
  unplaced: string[];
};

const validPoint = (p: { lat: number; lon: number }) => Number.isFinite(p.lat) && Number.isFinite(p.lon) && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180;

/** Which rows of a map spec land on the map and which do not. Choropleth rows are matched against the geometry, point rows need a valid latitude and longitude. */
export function placeRows(spec: MapSpec, index: GeoIndex | null): MapPlacement {
  if (spec.mode === "points") {
    const unplaced = (spec.points ?? []).flatMap((p, i) => (validPoint(p) ? [] : [p.name ?? `Row ${i + 1}`]));
    return { regions: [], unplaced };
  }
  const sums = new Map<string, number | null>();
  const unplaced: string[] = [];
  for (const r of spec.regions ?? []) {
    const name = index ? resolveRegion(index, r.key) : null;
    if (name === null) {
      unplaced.push(r.key);
      continue;
    }
    const prev = sums.get(name);
    sums.set(name, r.value === null ? (prev ?? null) : (prev ?? 0) + r.value);
  }
  return { regions: [...sums].map(([name, value]) => ({ name, value })), unplaced };
}

/** "3 rows could not be placed on the map", or null when everything is on it. */
export function unplacedNote(spec: MapSpec, placement: MapPlacement): string | null {
  const n = placement.unplaced.length;
  if (n === 0) return null;
  const rows = `${n} ${n === 1 ? "row" : "rows"}`;
  if (spec.mode === "points") return `${rows} without a valid latitude and longitude could not be placed on the map`;
  return `${rows} could not be placed on the map`;
}
