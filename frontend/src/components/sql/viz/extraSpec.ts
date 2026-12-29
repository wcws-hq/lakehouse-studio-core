// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { isScaleId, type HeatCell, type TreeNode } from "@/components/charts";
import type { ExecResult, VizConfig } from "../types";
import { cappedNotice, drawn, note, type Built } from "./built";
import { LIMITS } from "./limits";
import { formatNumber, num, xLabel } from "./model";

/** Cohort, sunburst, word cloud and map: the types that have no dashboard counterpart to borrow from. */
type Result = Pick<ExecResult, "columns" | "rows">;

const indexOf = (result: Result, name: string | null | undefined) => (name ? result.columns.findIndex((c) => c.name === name) : -1);

/** The label of the cohort a date falls in. A value that is not a date keeps its text. */
function bucketLabel(value: unknown, interval: VizConfig["interval"]): string {
  const text = xLabel(value);
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(text);
  if (!m) return text;
  if (interval === "day") return `${m[1]}-${m[2]}-${m[3]}`;
  if (interval === "week") {
    const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
    d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
    return d.toISOString().slice(0, 10);
  }
  return `${m[1]}-${m[2]}`;
}

/**
 * A retention grid: one row per cohort (the date bucket), one column per stage since that date.
 * The cell is the stage value as a percent of the cohort's population, or the plain value when normalizing is off.
 * Rows that land on the same cohort and stage add up. "Fill gaps with zeros" fills the stages a cohort has been observed
 * for but has no row at; stages after its last row stay empty because they have not happened yet.
 */
export function cohortSpec(cfg: VizConfig, result: Result): Built {
  const di = indexOf(result, cfg.x), si = indexOf(result, cfg.group), pi = indexOf(result, cfg.size), vi = indexOf(result, cfg.ys[0]?.column);
  const normalize = cfg.normalize;
  if (di < 0 || si < 0 || vi < 0) return note("Pick the date, stage and stage value columns to draw the cohort grid.");
  if (normalize && pi < 0) return note("Pick the bucket population size column, or turn off normalizing to percentages, to draw the cohort grid.");

  type Cohort = { size: number; cells: Map<number, number> };
  const cohorts = new Map<string, Cohort>();
  const stages = new Set<number>();
  for (const row of result.rows) {
    const stage = num(row[si]), value = num(row[vi]);
    if (stage === null || value === null) continue;
    const key = bucketLabel(row[di], cfg.interval);
    let c = cohorts.get(key);
    if (!c) { c = { size: 0, cells: new Map() }; cohorts.set(key, c); }
    c.cells.set(stage, (c.cells.get(stage) ?? 0) + value);
    stages.add(stage);
    const size = pi >= 0 ? num(row[pi]) : null;
    if (size !== null && size > c.size) c.size = size;
  }
  if (cohorts.size === 0) return note("The stage and stage value columns have no numbers to draw.");

  const allStages = [...stages].sort((a, b) => a - b);
  const stageList = allStages.slice(0, LIMITS.stages);
  const names = [...cohorts.keys()].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  const shown = names.slice(-LIMITS.cohorts);

  const cells: HeatCell[] = [];
  let max = 0;
  shown.forEach((name, y) => {
    const c = cohorts.get(name)!;
    const last = [...c.cells.keys()].reduce((a, b) => Math.max(a, b));
    stageList.forEach((stage, x) => {
      let value = c.cells.get(stage);
      if (value === undefined) {
        if (cfg.missing === "gap" || stage > last) return;
        value = 0;
      }
      const shownValue = normalize ? (c.size > 0 ? (value / c.size) * 100 : null) : value;
      if (shownValue !== null) max = Math.max(max, shownValue);
      cells.push({
        x, y, value: shownValue,
        extras: [{ label: "Stage value", value: formatNumber(value) }, ...(c.size > 0 ? [{ label: "People", value: formatNumber(c.size) }] : [])],
      });
    });
  });

  const notices = [
    names.length > shown.length ? cappedNotice(shown.length, names.length, "cohorts", "most recent") : "",
    allStages.length > stageList.length ? cappedNotice(stageList.length, allStages.length, "stages", "first") : "",
  ].filter(Boolean);
  return drawn({
    type: "heatmap",
    xs: stageList.map(String),
    ys: shown,
    cells,
    min: 0,
    max,
    scale: isScaleId(cfg.scale) ? cfg.scale : "blues",
    legend: true,
    labels: cfg.heatLabels !== false,
    format: normalize ? (v) => (v >= 99.95 ? "100%" : `${v.toFixed(1)}%`) : formatNumber,
    valueTitle: normalize ? "Share of cohort" : cfg.ys[0].column,
    x: { title: cfg.group ?? undefined },
    y: { title: cfg.x ?? undefined },
  }, notices.length > 0 ? notices.join(" ") : undefined);
}

type Branch = { total: number; children: Map<string, Branch> };

/**
 * A hierarchy from one to three columns, sized by the value column. Duplicate paths add up. At every level only the
 * largest groups are kept and the rest are summed into one "Other" slice, so the ring stays readable.
 */
export function sunburstSpec(cfg: VizConfig, result: Result): Built {
  const levels = (cfg.levels ?? []).map((name) => indexOf(result, name));
  const vi = indexOf(result, cfg.ys[0]?.column);
  if (levels.length === 0 || levels.some((i) => i < 0) || vi < 0) return note("Pick one to three hierarchy columns and a value column to draw the sunburst.");

  const root: Branch = { total: 0, children: new Map() };
  for (const row of result.rows) {
    const value = num(row[vi]);
    if (value === null || value <= 0) continue;
    let at = root;
    for (const li of levels) {
      const name = xLabel(row[li]);
      let next = at.children.get(name);
      if (!next) { next = { total: 0, children: new Map() }; at.children.set(name, next); }
      next.total += value;
      at = next;
    }
    root.total += value;
  }
  if (root.total === 0) return note("The value column has no positive numbers to draw.");

  let capped = false;
  const build = (b: Branch, depth: number): TreeNode[] => {
    const entries = [...b.children.entries()].sort((a, c) => c[1].total - a[1].total);
    const keep = LIMITS.sunburstChildren[depth] ?? 6;
    const head = entries.slice(0, keep);
    const nodes = head.map(([name, child]): TreeNode => (child.children.size > 0 && depth + 1 < levels.length ? { name, children: build(child, depth + 1), color: cfg.colors[name] || undefined } : { name, value: child.total, color: cfg.colors[name] || undefined }));
    const rest = entries.slice(keep);
    if (rest.length > 0) {
      capped = true;
      nodes.push({ name: "Other", value: rest.reduce((sum, [, child]) => sum + child.total, 0) });
    }
    return nodes;
  };
  const nodes = build(root, 0);
  return drawn({ type: "sunburst", nodes, format: formatNumber, valueTitle: cfg.ys[0].column },
    capped ? `Each ring shows its largest groups (${LIMITS.sunburstChildren.slice(0, levels.length).join(", then ")}, from the center out). The rest of each ring is grouped as Other.` : undefined);
}

const WORD_BREAK = /[^\p{L}\p{N}'-]+/u;

/**
 * Words with their frequency. With a frequency column each cell is one word or phrase and the values add up.
 * Without one, every cell is text: it is split into words (lower case) and each is counted, as the Databricks word cloud does.
 */
export function wordCloudSpec(cfg: VizConfig, result: Result): Built {
  const wi = indexOf(result, cfg.x);
  const fi = indexOf(result, cfg.ys[0]?.column);
  if (wi < 0) return note("Pick the column that holds the words to draw the word cloud.");
  const minLength = Math.max(1, Math.floor(cfg.minLength ?? 1));
  const minFrequency = Math.max(1, cfg.minFrequency ?? 1);

  const counts = new Map<string, number>();
  const add = (word: string, by: number) => {
    if (word.length >= minLength) counts.set(word, (counts.get(word) ?? 0) + by);
  };
  for (const row of result.rows) {
    const cell = row[wi];
    if (cell === null || cell === undefined) continue;
    if (fi >= 0) {
      const by = num(row[fi]);
      const word = xLabel(cell).trim();
      if (by !== null && by > 0 && word !== "") add(word, by);
    } else {
      for (const word of xLabel(cell).toLowerCase().split(WORD_BREAK)) if (word !== "") add(word, 1);
    }
  }
  const ranked = [...counts.entries()].filter(([, n]) => n >= minFrequency).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  if (ranked.length === 0) return note("No words are left with these limits. Lower the shortest word or the least frequency.", "No words to show");
  const words = ranked.slice(0, LIMITS.words).map(([text, value]) => ({ text, value, color: cfg.colors[text] || undefined }));
  return drawn({ type: "wordcloud", words, format: formatNumber, valueTitle: fi >= 0 ? cfg.ys[0].column : "Occurrences" },
    ranked.length > words.length ? cappedNotice(words.length, ranked.length, "words", "most frequent") : undefined);
}

/** Markers at latitude and longitude, or regions of a built-in map colored by value. Nothing is fetched: the geometry ships with the app. */
export function mapSpec(cfg: VizConfig, result: Result): Built {
  const scale = isScaleId(cfg.scale) ? cfg.scale : "blues";
  const geometry = cfg.geometry === "us-states" ? "us-states" : "world";
  const vi = indexOf(result, cfg.ys[0]?.column);
  const valueTitle = cfg.ys[0]?.column;

  if (cfg.mapMode === "choropleth") {
    const ri = indexOf(result, cfg.x);
    if (ri < 0 || vi < 0) return note("Pick the column that names the regions and a value column to draw the map.");
    const totals = new Map<string, number | null>();
    for (const row of result.rows) {
      const key = row[ri] === null || row[ri] === undefined ? "" : xLabel(row[ri]).trim();
      if (key === "") continue;
      const value = num(row[vi]);
      totals.set(key, value === null ? (totals.get(key) ?? null) : (totals.get(key) ?? 0) + value);
    }
    if (totals.size === 0) return note("The region column has no values to draw.");
    const ranked = [...totals.entries()].sort((a, b) => (b[1] ?? -Infinity) - (a[1] ?? -Infinity));
    const regions = ranked.slice(0, LIMITS.mapRegions).map(([key, value]) => ({ key, value }));
    return drawn({ type: "map", mode: "choropleth", geometry, regions, scale, legend: true, format: formatNumber, valueTitle },
      ranked.length > regions.length ? cappedNotice(regions.length, ranked.length, "regions") : undefined);
  }

  const lat = indexOf(result, cfg.lat), lon = indexOf(result, cfg.lon), ni = indexOf(result, cfg.x);
  if (lat < 0 || lon < 0) return note("Pick the latitude and longitude columns to place markers on the map.");
  const points: { lat: number; lon: number; value?: number | null; name?: string }[] = [];
  for (const row of result.rows) {
    const la = num(row[lat]), lo = num(row[lon]);
    if (la === null || lo === null || Math.abs(la) > 90 || Math.abs(lo) > 180) continue;
    points.push({ lat: la, lon: lo, value: vi >= 0 ? num(row[vi]) : undefined, name: ni >= 0 ? xLabel(row[ni]) : undefined });
  }
  if (points.length === 0) return note("No row has a latitude between -90 and 90 and a longitude between -180 and 180.", "No markers to show");
  const kept = vi >= 0 ? [...points].sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity)).slice(0, LIMITS.mapPoints) : points.slice(0, LIMITS.mapPoints);
  return drawn({ type: "map", mode: "points", geometry: "world", points: kept, scale, legend: vi >= 0, format: formatNumber, valueTitle },
    points.length > kept.length ? (vi >= 0 ? `Showing the ${kept.length.toLocaleString()} markers with the largest values of ${points.length.toLocaleString()}.` : cappedNotice(kept.length, points.length, "markers", "first")) : undefined);
}
