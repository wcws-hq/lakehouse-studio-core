// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Regression check for the map region matching and the word cloud layout (pure code, no browser).
 *
 *   cd frontend && bun scripts/check-chart-geo.ts
 *
 * Exits non-zero when a check fails. Covers: country codes, names and aliases (accents, case, punctuation), US state names and codes,
 * unmatched keys reported instead of dropped, duplicate keys added together, null values, invalid points, and a word layout that is
 * deterministic, stays inside the box and never overlaps.
 */
import { loadGeo, placeRows, unplacedNote } from "../src/components/charts/geo/regions";
import type { MapSpec } from "../src/components/charts/spec";
import { layoutWords } from "../src/components/charts/wordcloud-layout";

let failed = 0;
function check(name: string, ok: boolean, detail = "") {
  console.log(`${ok ? "ok    " : "FAIL  "}${name}${!ok && detail ? `  [${detail}]` : ""}`);
  if (!ok) failed++;
}

const choropleth = (geometry: MapSpec["geometry"], regions: MapSpec["regions"]): MapSpec => ({ type: "map", mode: "choropleth", geometry, regions, scale: "blues", legend: true });

const world = await loadGeo("world");
const states = await loadGeo("us-states");

// countries ----------------------------------------------------------------------------------------------------------------------
const same = ["US", "USA", "United States", "united states of america", "U.S.A."];
check("countries: code, name and aliases of one country land on one region", placeRows(choropleth("world", same.map((key) => ({ key, value: 1 }))), world).regions.length === 1);
const named = (key: string) => placeRows(choropleth("world", [{ key, value: 1 }]), world).regions[0]?.name;
check("countries: alpha-2 and alpha-3 agree", named("DE") === "Germany" && named("deu") === "Germany");
check("countries: accents, case and punctuation do not matter", named("CÔTE D’IVOIRE") === named("Cote d Ivoire") && named("Cote d Ivoire") !== undefined);
check("countries: common aliases", named("UK") === named("Great Britain") && named("Burma") === named("Myanmar") && named("Türkiye") === named("Turkey"));
check("countries: a leading 'the' is ignored", named("The Gambia") === named("Gambia") && named("the netherlands") === named("Netherlands"));
const sums = placeRows(choropleth("world", [{ key: "US", value: 2 }, { key: "USA", value: 3 }, { key: "France", value: null }]), world);
check("countries: keys of one region are added, a null stays null", sums.regions.find((r) => r.name === "United States")?.value === 5 && sums.regions.find((r) => r.name === "France")?.value === null);
const lost = placeRows(choropleth("world", [{ key: "Atlantis", value: 1 }, { key: "", value: 1 }, { key: "Narnia", value: 1 }, { key: "US", value: 1 }]), world);
check("countries: keys that match nothing are reported, never dropped silently", lost.unplaced.join("|") === "Atlantis||Narnia", lost.unplaced.join("|"));
check("countries: the note says how many rows could not be placed", unplacedNote(choropleth("world", []), lost) === "3 rows could not be placed on the map");
check("countries: one row reads in the singular", unplacedNote(choropleth("world", []), { regions: [], unplaced: ["x"] }) === "1 row could not be placed on the map");
check("countries: nothing unplaced, no note", unplacedNote(choropleth("world", []), { regions: [], unplaced: [] }) === null);

// states -------------------------------------------------------------------------------------------------------------------------
const stateName = (key: string) => placeRows(choropleth("us-states", [{ key, value: 1 }]), states).regions[0]?.name;
check("states: name, USPS code and US-CA all land on California", stateName("California") === "California" && stateName("ca") === "California" && stateName("US-CA") === "California");
check("states: District of Columbia by name, code and common spelling", stateName("DC") === "District of Columbia" && stateName("Washington DC") === "District of Columbia");
check("states: a place that is not a state is reported", placeRows(choropleth("us-states", [{ key: "Ontario", value: 1 }, { key: "XX", value: 1 }]), states).unplaced.length === 2);

// points -------------------------------------------------------------------------------------------------------------------------
const points: MapSpec = { type: "map", mode: "points", geometry: "world", scale: "blues", legend: false, points: [
  { lat: 1, lon: 1, name: "ok" }, { lat: NaN, lon: 3, name: "no latitude" }, { lat: 91, lon: 0 }, { lat: 0, lon: 181, name: "far east" },
] };
check("points: a missing or out-of-range coordinate is reported by label", placeRows(points, null).unplaced.join("|") === "no latitude|Row 3|far east", placeRows(points, null).unplaced.join("|"));
check("points: the note names the cause", unplacedNote(points, placeRows(points, null)) === "3 rows without a valid latitude and longitude could not be placed on the map");

// word cloud layout --------------------------------------------------------------------------------------------------------------
const measure = (text: string, size: number) => text.length * size * 0.56;
const words = Array.from({ length: 150 }, (_, i) => `word${"x".repeat(i % 7)}${i}`);
const values = words.map((_, i) => 1000 / (i + 1));
for (const [W, H] of [[300, 200], [600, 350], [1000, 600]] as const) {
  const layout = layoutWords(words, values, W, H, measure);
  const boxes = layout.flatMap((b, i) => (b ? [{ x0: b.x - measure(words[i], b.size) / 2, x1: b.x + measure(words[i], b.size) / 2, y0: b.y - b.size * 0.56, y1: b.y + b.size * 0.56 }] : []));
  let overlaps = 0;
  let outside = 0;
  boxes.forEach((a, i) => {
    if (a.x0 < 0 || a.y0 < 0 || a.x1 > W || a.y1 > H) outside++;
    for (const b of boxes.slice(i + 1)) if (a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0) overlaps++;
  });
  check(`cloud ${W}x${H}: places words, none overlap, none leave the box`, boxes.length > 0 && overlaps === 0 && outside === 0, `${boxes.length} placed, ${overlaps} overlaps, ${outside} outside`);
  check(`cloud ${W}x${H}: the same input gives the same picture`, JSON.stringify(layoutWords(words, values, W, H, measure)) === JSON.stringify(layout));
}
check("cloud: the largest value gets the largest size", (() => { const l = layoutWords(words.slice(0, 20), values.slice(0, 20), 600, 350, measure); return l[0]!.size >= Math.max(...l.flatMap((b) => (b ? [b.size] : []))); })());
check("cloud: a box too small for anything places nothing instead of failing", layoutWords(["a", "b"], [2, 1], 10, 10, measure).every((b) => b === null));
check("cloud: no words, no layout", layoutWords([], [], 600, 350, measure).length === 0);

console.log(failed ? `\n${failed} failed` : "\nall passed");
process.exit(failed ? 1 : 0);
