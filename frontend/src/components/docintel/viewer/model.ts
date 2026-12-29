// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { BBox, Block, BlockType, ClassificationResult, DocTable, FieldResult, ParsedDocument, ResolvedRef, RunRecord } from "../types";
import { confidenceTone, fmtPct, isMoney, moneyText } from "../ui";
import { columnKind } from "./cellTypes";

// ---------------------------------------------------------------- layers and overlays

export type LayerId = "blocks" | "tables" | "figures" | "fields";
export type Layers = Record<LayerId, boolean>;

/** Layer order is also the stacking order of the boxes: fields on top, blocks at the bottom. */
export const LAYER_ORDER: LayerId[] = ["blocks", "figures", "tables", "fields"];
export const LAYER_META: Record<LayerId, { label: string; key: string; color: string }> = {
  blocks: { label: "Blocks", key: "B", color: "var(--accent)" },
  figures: { label: "Figures", key: "G", color: "var(--accent-2)" },
  tables: { label: "Tables", key: "T", color: "var(--accent-3)" },
  fields: { label: "Fields", key: "F", color: "var(--ok)" },
};
const TONE_COLOR = { ok: "var(--ok)", warn: "var(--warn)", err: "var(--err)", neutral: "var(--faint)" } as const;

export const BLOCK_LABEL: Record<BlockType, string> = {
  paragraph: "Paragraph", heading: "Heading", list: "List", table: "Table", figure: "Figure", formula: "Formula", header: "Page header", footer: "Page footer", caption: "Caption", code: "Code", other: "Other",
};
const SOURCE_LABEL: Record<Block["source"], string> = { text_layer: "Text layer", ocr: "OCR", native: "Native", layout_model: "Layout model" };
const CITATION_SOURCE: Record<string, string> = { llm: "Language model", rule: "Rule", table: "Table cell", review: "Reviewer", model: "Model" };
export const citationSourceLabel = (s: string): string => CITATION_SOURCE[s] ?? s;

type TipRow = [string, string];
/** One box drawn over a page image. `bbox` is 0..1 of the page, origin top-left, so it maps to percentages. */
export type Overlay = {
  id: string; layer: LayerId; page: number; bbox: BBox;
  /** Accessible name of the box. */
  name: string;
  /** Heading, text and facts of the hover card. */
  title: string; text: string; rows: TipRow[];
  /** CSS color reference (a theme variable). */
  color: string;
  /** Field boxes: the label drawn on the box. */
  chip?: string;
  field?: string; item?: number | null; cite?: number | null;
  blockId?: string; table?: number; cell?: number | null;
};

export type Selection =
  | { kind: "field"; name: string; item: number | null; cite: number | null }
  | { kind: "block"; id: string }
  | { kind: "table"; index: number; cell: number | null }
  /** Any one box by its id (the evidence of a label). */
  | { kind: "box"; id: string };

export function isSelected(o: Overlay, s: Selection | null): boolean {
  if (!s) return false;
  if (s.kind === "field") return o.field === s.name && (s.item == null || o.item === s.item) && (s.cite == null || o.cite === s.cite);
  if (s.kind === "block") return o.blockId === s.id && o.cell == null;
  if (s.kind === "box") return o.id === s.id;
  return o.table === s.index && (s.cell == null ? o.cell == null : o.cell === s.cell);
}

export function isMarkSelected(m: Mark, s: Selection | null): boolean {
  if (!s) return false;
  if (s.kind === "field") return m.field === s.name && (s.item == null || m.item === s.item) && (s.cite == null || m.cite === s.cite);
  return s.kind === "box" && m.id === s.id;
}

export function snippet(text: string, max: number): string {
  const t = text.replace(/\s+/g, " ").trim();
  return t.length > max ? `${t.slice(0, max - 1).trimEnd()}...` : t;
}

/** Plain display of any JSON value (extracted values, bindings, parameters). */
export function formatValue(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") return v;
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(6)));
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (isMoney(v)) return moneyText(v);
  return JSON.stringify(v);
}

/** The value a field shows: the normalized one when there is one, else the raw text. */
export function fieldValue(f: FieldResult): unknown {
  return f.normalized_value ?? f.value;
}

export function blockOverlays(doc: ParsedDocument): Overlay[] {
  const out: Overlay[] = [];
  let tableIndex = -1;
  for (const b of doc.blocks) {
    const isTable = b.type === "table" && b.table != null;
    if (isTable) tableIndex++;
    if (!b.bbox) continue;
    const layer: LayerId = isTable ? "tables" : b.type === "figure" ? "figures" : "blocks";
    const label = BLOCK_LABEL[b.type];
    const rows: TipRow[] = [["Type", label], ["Page", String(b.page)]];
    if (isTable && b.table) rows.push(["Size", `${b.table.rows} rows x ${b.table.cols} columns`]);
    if (b.confidence != null) rows.push(["Confidence", fmtPct(b.confidence)]);
    rows.push(["Source", SOURCE_LABEL[b.source]]);
    const text = isTable ? (b.table?.caption ?? "") : b.type === "figure" ? (b.figure?.caption ?? b.figure?.description ?? b.text) : b.text;
    out.push({
      id: `b:${b.id}`, layer, page: b.page, bbox: b.bbox, name: text ? `${label}: ${snippet(text, 80)}` : label, title: label, text: snippet(text, 320), rows,
      color: LAYER_META[layer].color, blockId: b.id, table: isTable ? tableIndex : undefined,
    });
  }
  return out;
}

/** The cells of one table that carry a box: shown while that table is selected. */
export function cellOverlays(b: Block, tableIndex: number): Overlay[] {
  const out: Overlay[] = [];
  b.table?.cells.forEach((c, i) => {
    if (!c.bbox) return;
    out.push({
      id: `c:${b.id}:${i}`, layer: "tables", page: b.page, bbox: c.bbox, name: `Table cell, row ${c.row + 1}, column ${c.col + 1}${c.text ? `: ${snippet(c.text, 60)}` : ""}`,
      title: `Row ${c.row + 1}, column ${c.col + 1}`, text: snippet(c.text, 320), rows: c.confidence != null ? [["Confidence", fmtPct(c.confidence)]] : [],
      color: LAYER_META.tables.color, blockId: b.id, table: tableIndex, cell: i,
    });
  });
  return out;
}

/** One box per citation of each extracted field (and of each row of an array field), colored by the field's confidence. */
export function fieldOverlays(fields: Record<string, FieldResult>, edited: ReadonlySet<string>): Overlay[] {
  const out: Overlay[] = [];
  for (const [name, f] of Object.entries(fields)) {
    const color = TONE_COLOR[confidenceTone(f.confidence)];
    const suffix = edited.has(name) ? " (edited)" : "";
    const add = (c: FieldResult["citations"][number], ci: number, item: number | null, conf: number) => {
      if (c.page == null || !c.bbox) return;
      const chip = item == null ? name : `${name}[${item + 1}]`;
      const rows: TipRow[] = [["Field", chip], ["Confidence", fmtPct(conf)], ["Page", String(c.page)], ["Found by", citationSourceLabel(c.source)], ["Grounded", c.grounded ? `Yes, match ${fmtPct(c.match_score)}` : "No"]];
      out.push({
        id: `f:${name}:${item ?? "-"}:${ci}`, layer: "fields", page: c.page, bbox: c.bbox, name: `Field ${chip}${suffix}${c.quote ? `: ${snippet(c.quote, 60)}` : ""}`, title: chip, text: snippet(c.quote, 320), rows,
        color, chip: `${chip}${suffix}`, field: name, item, cite: ci,
      });
    };
    f.citations.forEach((c, ci) => add(c, ci, null, f.confidence));
    f.items?.forEach((it, ii) => it.citations.forEach((c, ci) => add(c, ci, ii, it.confidence)));
  }
  return out;
}

/** One box per citation of the classification: where the document says what kind of document it is. */
export function labelOverlays(cls: ClassificationResult | null): Overlay[] {
  const out: Overlay[] = [];
  if (!cls) return out;
  const top = cls.labels[0];
  const label = top && !cls.unknown ? top.label : "Unknown";
  const color = TONE_COLOR[confidenceTone(top?.confidence)];
  cls.citations.forEach((c, ci) => {
    if (c.page == null || !c.bbox) return;
    out.push({
      id: `l:${ci}`, layer: "fields", page: c.page, bbox: c.bbox, name: `Evidence for the label ${label}${c.quote ? `: ${snippet(c.quote, 60)}` : ""}`, title: `Label ${label}`, text: snippet(c.quote, 320),
      rows: [["Page", String(c.page)], ["Found by", citationSourceLabel(c.source)], ["Grounded", c.grounded ? `Yes, match ${fmtPct(c.match_score)}` : "No"]], color, chip: `Label: ${label}`,
    });
  });
  return out;
}

/** What a click on a box or a mark tells the viewer: which field, label evidence, block or table cell it was. */
export type Clicked = Pick<Overlay, "id" | "field" | "item" | "cite" | "blockId" | "table" | "cell">;

/**
 * A cited passage of a page that has no geometry (Word, HTML, spreadsheets and the like): the quote, found by block and text rather than by box.
 * The flow view of the page marks it in place of an overlay box; `id` equals the id the box would have had, so selection works the same way.
 */
export type Mark = {
  id: string; page: number; quote: string; color: string; chip: string; name: string; blockId: string | null;
  field?: string; item?: number | null; cite?: number | null;
};

/** One mark per grounded citation without a box, for the fields (and the rows of array fields) and the label. Citations that carry no quote and no block cannot be placed. */
export function flowMarks(fields: Record<string, FieldResult>, edited: ReadonlySet<string>, cls: ClassificationResult | null): Mark[] {
  const out: Mark[] = [];
  const place = (c: FieldResult["citations"][number]) => c.page != null && !c.bbox && (c.quote.trim() !== "" || c.block_id != null);
  for (const [name, f] of Object.entries(fields)) {
    const color = TONE_COLOR[confidenceTone(f.confidence)];
    const suffix = edited.has(name) ? " (edited)" : "";
    const add = (c: FieldResult["citations"][number], ci: number, item: number | null) => {
      if (!place(c)) return;
      const chip = item == null ? name : `${name}[${item + 1}]`;
      out.push({
        id: `f:${name}:${item ?? "-"}:${ci}`, page: c.page as number, quote: c.quote, blockId: c.block_id, color, chip: `${chip}${suffix}`, name: `Field ${chip}${suffix}${c.quote ? `: ${snippet(c.quote, 60)}` : ""}`,
        field: name, item, cite: ci,
      });
    };
    f.citations.forEach((c, ci) => add(c, ci, null));
    f.items?.forEach((it, ii) => it.citations.forEach((c, ci) => add(c, ci, ii)));
  }
  if (cls) {
    const top = cls.labels[0];
    const label = top && !cls.unknown ? top.label : "Unknown";
    const color = TONE_COLOR[confidenceTone(top?.confidence)];
    cls.citations.forEach((c, ci) => {
      if (!place(c)) return;
      out.push({ id: `l:${ci}`, page: c.page as number, quote: c.quote, blockId: c.block_id, color, chip: `Label: ${label}`, name: `Evidence for the label ${label}${c.quote ? `: ${snippet(c.quote, 60)}` : ""}` });
    });
  }
  return out;
}

// ---------------------------------------------------------------- tables

/** Dense rows x columns grid; the text of a spanned cell repeats in every position it covers. */
function tableGrid(t: DocTable): string[][] {
  const g: string[][] = Array.from({ length: t.rows }, () => Array.from({ length: t.cols }, () => ""));
  for (const c of t.cells) {
    for (let r = c.row; r < Math.min(t.rows, c.row + c.row_span); r++) for (let k = c.col; k < Math.min(t.cols, c.col + c.col_span); k++) g[r][k] = c.text;
  }
  return g;
}

/**
 * Column names and body rows as the table API and the SQL functions give them (the header rows joined, repeated names numbered). Columns
 * that hold only numbers or only dates carry a SQL type and canonical values, so Excel and Parquet get typed cells (see `columnKind`).
 */
export function tableFrame(t: DocTable): { columns: { name: string; type?: string }[]; rows: string[][] } {
  const g = tableGrid(t);
  const head = t.rows ? Math.min(Math.max(t.header_rows, 1), t.rows) : 0;
  const seen = new Map<string, number>();
  const body = g.slice(head).map((r) => [...r]);
  const columns = Array.from({ length: t.cols }, (_, c) => {
    const parts: string[] = [];
    for (let r = 0; r < head; r++) {
      const text = g[r][c].trim();
      if (text && !parts.includes(text)) parts.push(text);
    }
    const base = parts.join(" ") || `col_${c + 1}`;
    const n = (seen.get(base) ?? 0) + 1;
    seen.set(base, n);
    const kind = columnKind(body.map((r) => r[c]));
    if (kind) kind.values.forEach((v, r) => { body[r][c] = v ?? ""; });
    return { name: n === 1 ? base : `${base}_${n}`, type: kind?.type };
  });
  return { columns, rows: body };
}

// ---------------------------------------------------------------- runs

export const RUN_KIND_LABEL: Record<RunRecord["kind"], string> = { parse: "Parse", extract: "Extraction", classify: "Classification", decide: "Decision", process: "Process" };

export function isDryRun(run: RunRecord): boolean {
  const p = run.versions.options?.process as { dry_run?: boolean } | undefined;
  return p?.dry_run === true;
}

/** The run the viewer shows by default: the newest process run that was not a dry run. */
export function defaultRun(runs: RunRecord[]): RunRecord | null {
  const process = runs.filter((r) => r.kind === "process");
  return process.find((r) => !isDryRun(r)) ?? process[0] ?? null;
}

export const refLabel = (r: ResolvedRef | null | undefined): string => (r ? `${r.name}@${r.version}` : "-");

// ---------------------------------------------------------------- outcome diff

export type FieldChange = {
  name: string; before: unknown; after: unknown; beforeStatus: string | null; afterStatus: string | null; beforeConfidence: number | null; afterConfidence: number | null; changed: boolean;
};
export type RunDiff = {
  fields: FieldChange[];
  labels: { before: string[]; after: string[]; changed: boolean; beforeConfidence: number | null; afterConfidence: number | null };
  decision: { before: string | null; after: string | null; changed: boolean; fired: { before: string[]; after: string[]; added: string[]; removed: string[] } };
  versions: { kind: string; before: string; after: string; changed: boolean }[];
  usage: { key: string; label: string; before: number | null; after: number | null }[];
};

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/** What changed between two runs of the same document: values, labels, the decision and its rules, the versions used and the cost. */
export function diffRuns(before: RunRecord, after: RunRecord): RunDiff {
  const bf = before.extraction?.fields ?? {};
  const af = after.extraction?.fields ?? {};
  const names = [...new Set([...Object.keys(bf), ...Object.keys(af)])];
  const fields = names.map((name): FieldChange => {
    const b = bf[name];
    const a = af[name];
    const bv = b ? fieldValue(b) : null;
    const av = a ? fieldValue(a) : null;
    return {
      name, before: bv, after: av, beforeStatus: b?.status ?? null, afterStatus: a?.status ?? null, beforeConfidence: b?.confidence ?? null, afterConfidence: a?.confidence ?? null,
      changed: !same(bv, av) || (b?.status ?? null) !== (a?.status ?? null),
    };
  });
  const lb = before.classification?.unknown ? [] : (before.classification?.labels ?? []);
  const la = after.classification?.unknown ? [] : (after.classification?.labels ?? []);
  const lbNames = lb.map((l) => l.label);
  const laNames = la.map((l) => l.label);
  const fb = (before.decision?.fired ?? []).map((f) => f.rule_id);
  const fa = (after.decision?.fired ?? []).map((f) => f.rule_id);
  const refs: [string, ResolvedRef | null, ResolvedRef | null][] = [
    ["Schema", before.versions.schema_ref, after.versions.schema_ref], ["Taxonomy", before.versions.taxonomy_ref, after.versions.taxonomy_ref], ["Policy", before.versions.policy_ref, after.versions.policy_ref],
  ];
  const ub = before.usage;
  const ua = after.usage;
  const usage = ([["pages", "Pages"], ["tokens_in", "Tokens in"], ["tokens_out", "Tokens out"], ["model_calls", "Model calls"], ["cache_hits", "Cache hits"], ["parse_ms", "Parse time"], ["llm_ms", "Model time"], ["total_ms", "Total time"], ["cost_usd", "Cost"]] as const)
    .map(([key, label]) => ({ key, label, before: ub[key] ?? null, after: ua[key] ?? null }));
  return {
    fields,
    labels: { before: lbNames, after: laNames, changed: !same(lbNames, laNames), beforeConfidence: lb[0]?.confidence ?? null, afterConfidence: la[0]?.confidence ?? null },
    decision: {
      before: before.decision?.outcome ?? null, after: after.decision?.outcome ?? null, changed: (before.decision?.outcome ?? null) !== (after.decision?.outcome ?? null) || !same([...fb].sort(), [...fa].sort()),
      fired: { before: fb, after: fa, added: fa.filter((x) => !fb.includes(x)), removed: fb.filter((x) => !fa.includes(x)) },
    },
    versions: refs.map(([kind, b, a]) => ({ kind, before: refLabel(b), after: refLabel(a), changed: (b?.content_hash ?? null) !== (a?.content_hash ?? null) })),
    usage,
  };
}

// ---------------------------------------------------------------- remembered choices

export function readStored<T>(key: string, fallback: T): T {
  try {
    const raw = window.localStorage.getItem(key);
    return raw === null ? fallback : (JSON.parse(raw) as T);
  } catch {
    return fallback;
  }
}

export function writeStored(key: string, value: unknown): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch { /* private mode: the choice just is not remembered */ }
}

/** Offers `text` to the browser as a file download. */
export function saveAs(fileName: string, text: string, type: string): void {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = fileName;
  a.click();
  URL.revokeObjectURL(url);
}
