// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { plainText } from "./format";

type Named = { name: string };
type Frame = { columns: readonly Named[]; rows: readonly (readonly unknown[])[] };

const PLAIN_NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

/** A text cell a spreadsheet would run as a formula (=, +, -, @ or a control character first) is prefixed with an apostrophe. Numbers stay numbers. */
function safeText(v: unknown): string {
  const s = plainText(v);
  return typeof v !== "number" && /^[=+\-@\t\r]/.test(s) && !PLAIN_NUMBER.test(s) ? `'${s}` : s;
}

function csvCell(v: unknown): string {
  const s = safeText(v);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function tsvCell(v: unknown): string {
  return safeText(v).replace(/[\t\r\n]+/g, " ");
}

function mdCell(v: unknown): string {
  return plainText(v).replace(/\\/g, "\\\\").replace(/\|/g, "\\|").replace(/\r?\n/g, "<br>");
}

/** A GitHub flavoured markdown table. */
export function toMarkdown(f: Frame): string {
  const head = `| ${f.columns.map((c) => mdCell(c.name)).join(" | ")} |`;
  const rule = `| ${f.columns.map(() => "---").join(" | ")} |`;
  return [head, rule, ...f.rows.map((r) => `| ${r.map(mdCell).join(" | ")} |`)].join("\n");
}

export function toCsv(f: Frame): string {
  const lines = [f.columns.map((c) => csvCell(c.name)).join(",")];
  for (const r of f.rows) lines.push(r.map(csvCell).join(","));
  return lines.join("\r\n");
}

export function toTsv(f: Frame): string {
  return [f.columns.map((c) => tsvCell(c.name)).join("\t"), ...f.rows.map((r) => r.map(tsvCell).join("\t"))].join("\n");
}

/** Rows as an array of objects keyed by column name. */
export function toJson(f: Frame): string {
  return JSON.stringify(f.rows.map((r) => Object.fromEntries(f.columns.map((c, i) => [c.name, r[i]]))), null, 2);
}

/** Tab separated cells without a header, for copying a range. */
export function cellsToTsv(rows: readonly (readonly unknown[])[]): string {
  return rows.map((r) => r.map(tsvCell).join("\t")).join("\n");
}

export function downloadText(filename: string, text: string, mime: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: mime }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** A file name safe on every OS, without extension. */
export function safeFileName(name: string, fallback = "results"): string {
  return name.replace(/[^\w.-]+/g, "_") || fallback;
}
