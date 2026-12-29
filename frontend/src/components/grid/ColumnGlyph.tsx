// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Braces, Brackets, Calendar, CircleHelp, Clock, Binary, ToggleLeft } from "lucide-react";

/** Hue token of each family of types: numbers cyan, text violet, dates amber, booleans emerald, nested blue, everything else muted. */
const HUE = { number: "var(--accent-3)", text: "var(--accent-2)", date: "var(--accent-5)", boolean: "var(--accent-4)", nested: "var(--accent)", other: "var(--muted)" } as const;

/** Small type marker shown before a column name: integer, decimal, text, date and so on, tinted by the family of the type. */
export function ColumnGlyph({ type, size = 14 }: { type: string; size?: number }) {
  const t = type.toUpperCase();
  const base = t.replace(/\(.*$/, "").trim();
  const text = (s: string, color: string) => (
    <span title={type} className="inline-flex shrink-0 items-center justify-center font-semibold leading-none" style={{ minWidth: size, fontSize: Math.round(size * 0.72), color }}>{s}</span>
  );
  const icon = (Glyph: typeof Calendar, color: string) => <Glyph size={size} aria-label={type} className="shrink-0" style={{ color }}><title>{type}</title></Glyph>;
  if (/^U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?\d*$/.test(base)) return text("123", HUE.number);
  if (base === "DECIMAL" || base === "NUMERIC" || base === "NUMBER") return text(".00", HUE.number);
  if (/^(DOUBLE|DOUBLE PRECISION|FLOAT\d*|REAL)$/.test(base)) return text("1.2", HUE.number);
  if (/^(STRING|VARCHAR|TEXT|CHAR|CHARACTER|CHARACTER VARYING|BPCHAR)$/.test(base)) return text("ABC", HUE.text);
  if (base.startsWith("BOOL")) return icon(ToggleLeft, HUE.boolean);
  if (base === "DATE") return icon(Calendar, HUE.date);
  if (base.startsWith("TIMESTAMP") || base.startsWith("TIME") || base === "DATETIME") return icon(Clock, HUE.date);
  if (/ARRAY|LIST|\[\]$/.test(t)) return icon(Brackets, HUE.nested);
  if (/STRUCT|MAP|JSON|ROW|VARIANT/.test(t)) return icon(Braces, HUE.nested);
  if (/BLOB|BINARY|BYTEA/.test(base)) return icon(Binary, HUE.other);
  return icon(CircleHelp, HUE.other);
}
