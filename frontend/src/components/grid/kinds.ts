// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** How a column is shown, sorted and filtered, derived from its SQL type. */
export type ColumnKind = "number" | "date" | "boolean" | "text" | "nested" | "binary";

const NUMBER = /^(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?\d*|DOUBLE|FLOAT\d*|REAL|DECIMAL|NUMERIC|NUMBER|(BIG|SMALL)?SERIAL)\b/;
const DATE = /^(DATE|TIME|TIMESTAMP|DATETIME)/;
const BINARY = /BLOB|BINARY|BYTEA/;
const NESTED = /ARRAY|STRUCT|MAP|LIST|JSON|VARIANT|^ROW\b|\[\]$/;

/** Kind for a SQL type name such as INTEGER, DECIMAL(18,2), TIMESTAMP WITH TIME ZONE or STRUCT(a INT). Unknown types are text. */
export function typeKind(sqlType: string | undefined): ColumnKind {
  if (!sqlType) return "text";
  const t = sqlType.toUpperCase().trim();
  const base = t.replace(/\(.*$/, "").trim();
  if (BINARY.test(base)) return "binary";
  if (NESTED.test(t)) return "nested";
  if (NUMBER.test(base)) return "number";
  if (DATE.test(base)) return "date";
  if (/^BOOL/.test(base)) return "boolean";
  return "text";
}

/** SQL type name that stands in for a kind when the column has no declared type, so glyphs and tooltips still fit. */
export const KIND_TYPE: Record<ColumnKind, string> = { number: "DOUBLE", date: "TIMESTAMP", boolean: "BOOLEAN", nested: "STRUCT", binary: "BINARY", text: "STRING" };

/** Kind implied by one sample value, for columns that arrive without a declared type. */
export function valueKind(v: unknown): ColumnKind {
  if (typeof v === "number") return "number";
  if (typeof v === "boolean") return "boolean";
  if (v !== null && typeof v === "object") return "nested";
  return "text";
}
