// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { LabelSpec } from "../types";
import { MAX_DEPTH, MAX_EXAMPLE_CHARS, MAX_NAME_CHARS, SEP, ensurePath } from "./tree";

/** The columns of a label CSV, in the order they are expected when the file has no header row. */
export const CSV_COLUMNS = ["path", "description", "example"] as const;

export type CsvRow = { line: number; path: string; description: string; example: string; error: string | null };
type CsvLabels = { rows: CsvRow[]; labels: LabelSpec[]; header: boolean };

/** RFC 4180 style parser: quoted fields with doubled quotes and line breaks, comma, semicolon or tab separated (taken from the first line). */
function parseCsv(text: string): string[][] {
  const src = text.replace(/^\uFEFF/, "");
  const firstLine = src.split(/\r?\n/, 1)[0] ?? "";
  const delimiter = [",", ";", "\t"].map((d) => ({ d, n: firstLine.split(d).length })).sort((a, b) => b.n - a.n)[0].d;
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < src.length; i++) {
    const c = src[i];
    if (quoted) {
      if (c === "\"") {
        if (src[i + 1] === "\"") { field += "\""; i++; } else quoted = false;
      } else field += c;
    } else if (c === "\"" && field === "") quoted = true;
    else if (c === delimiter) { row.push(field); field = ""; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && src[i + 1] === "\n") i++;
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
    } else field += c;
  }
  if (field !== "" || row.length > 0) { row.push(field); rows.push(row); }
  return rows.filter((r) => r.some((cell) => cell.trim() !== ""));
}

const HEADER_NAMES: Record<(typeof CSV_COLUMNS)[number], string[]> = {
  path: ["path", "label", "name"],
  description: ["description", "desc"],
  example: ["example", "examples", "text"],
};

/**
 * Reads `path,description,example` rows into a label tree. A path such as `finance/invoice` creates the group and its label; a path that
 * appears on several rows collects one example per row and keeps the first description. A header row is recognized by its names; without
 * one the columns are taken in the order path, description, example.
 */
export function readLabelCsv(text: string): CsvLabels {
  const table = parseCsv(text);
  const head = table[0]?.map((c) => c.trim().toLowerCase()) ?? [];
  const header = head.length > 0 && HEADER_NAMES.path.includes(head[0]);
  const col = (key: (typeof CSV_COLUMNS)[number], fallback: number): number => {
    if (!header) return fallback;
    const at = head.findIndex((h) => HEADER_NAMES[key].includes(h));
    return at;
  };
  const iPath = col("path", 0), iDesc = col("description", 1), iEx = col("example", 2);
  const cell = (r: string[], i: number) => (i >= 0 ? (r[i] ?? "").trim() : "");
  const labels: LabelSpec[] = [];
  const rows: CsvRow[] = [];
  table.slice(header ? 1 : 0).forEach((r, n) => {
    const path = cell(r, iPath);
    const description = cell(r, iDesc);
    const example = cell(r, iEx);
    const parts = path.split(SEP).map((p) => p.trim());
    let error: string | null = null;
    if (!path) error = "The path is empty.";
    else if (parts.some((p) => !p)) error = "The path has an empty level.";
    else if (parts.length > MAX_DEPTH) error = `The path has ${parts.length} levels; the most allowed is ${MAX_DEPTH}.`;
    else if (parts.some((p) => p.length > MAX_NAME_CHARS)) error = `A level of the path is longer than ${MAX_NAME_CHARS} characters.`;
    else if (example.length > MAX_EXAMPLE_CHARS) error = `The example has ${example.length} characters; the most allowed is ${MAX_EXAMPLE_CHARS}.`;
    rows.push({ line: n + 1 + (header ? 1 : 0), path, description, example, error });
    if (error) return;
    const node = ensurePath(labels, parts);
    if (description && !node.description) node.description = description;
    if (example && !node.examples.includes(example)) node.examples.push(example);
  });
  return { rows, labels, header };
}

export const EXAMPLE_COLUMNS = ["text", "label"] as const;
const MAX_EXAMPLE_TEXT = 20000;

export type ExampleRow = { line: number; text: string; labels: string[]; error: string | null };

/**
 * Reads `text,label` rows into training examples. A header row is recognized by its names; without one the columns are text, label. Several
 * labels of one text are separated by `|`. Labels are matched to the leaf labels of the saved taxonomy (any case) and a taxonomy that takes
 * one label per document refuses a row with more.
 */
export function readExampleCsv(text: string, leaves: readonly string[], multi: boolean): { rows: ExampleRow[]; header: boolean } {
  const table = parseCsv(text);
  const head = table[0]?.map((c) => c.trim().toLowerCase()) ?? [];
  const header = head.length > 1 && ["text", "example", "document"].includes(head[0]) && ["label", "labels"].includes(head[1]);
  const byLower = new Map(leaves.map((l) => [l.toLowerCase(), l]));
  const rows = table.slice(header ? 1 : 0).map((r, n): ExampleRow => {
    const body = (r[0] ?? "").trim();
    const asked = (r[1] ?? "").split("|").map((l) => l.trim()).filter(Boolean);
    const labels = asked.map((l) => byLower.get(l.toLowerCase()) ?? l);
    const unknown = labels.find((l) => !leaves.includes(l));
    let error: string | null = null;
    if (!body) error = "The text is empty.";
    else if (body.length > MAX_EXAMPLE_TEXT) error = `The text has ${body.length} characters; the most allowed is ${MAX_EXAMPLE_TEXT}.`;
    else if (labels.length === 0) error = "The label is empty.";
    else if (unknown) error = `"${unknown}" is not a label of the saved version.`;
    else if (!multi && labels.length > 1) error = "This taxonomy takes one label per document.";
    return { line: n + 1 + (header ? 1 : 0), text: body, labels, error };
  });
  return { rows, header };
}
