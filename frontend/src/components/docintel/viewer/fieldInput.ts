// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { isMoney, moneyInput, parseMoney } from "../ui";

type Parsed = { ok: true; value: unknown } | { ok: false; error: string };

/** The text a value starts as in an input of its field type (a date input needs `yyyy-mm-dd`, a select needs `true` or `false`). */
export function toText(type: string, v: unknown): string {
  if (v === null || v === undefined) return "";
  if (type === "boolean") return v === true || v === "true" ? "true" : v === false || v === "false" ? "false" : "";
  if (type === "date") {
    const s = String(v);
    return /^\d{4}-\d{2}-\d{2}/.test(s) ? s.slice(0, 10) : "";
  }
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  if (isMoney(v)) return moneyInput(v);
  return JSON.stringify(v, null, 2);
}

/** Turns what was typed into the value to record for a field of `type`; an empty input clears the value (null). */
export function parseText(type: string, text: string): Parsed {
  const t = text.trim();
  if (t === "") return { ok: true, value: null };
  switch (type) {
    case "number": {
      const n = Number(t);
      return Number.isFinite(n) ? { ok: true, value: n } : { ok: false, error: "Enter a number, for example 1250.50." };
    }
    case "currency": {
      const m = parseMoney(t);
      return m === null ? { ok: false, error: "Enter an amount, with its currency if it differs from the default: 1250.50 EUR." } : { ok: true, value: m };
    }
    case "integer": {
      const n = Number(t);
      return Number.isInteger(n) ? { ok: true, value: n } : { ok: false, error: "Enter a whole number." };
    }
    case "boolean":
      return { ok: true, value: t === "true" };
    case "array":
    case "object":
      try {
        return { ok: true, value: JSON.parse(t) as unknown };
      } catch {
        return { ok: false, error: "Enter valid JSON." };
      }
    default:
      return { ok: true, value: t };
  }
}

export const isNumeric = (type: string): boolean => type === "number" || type === "integer" || type === "currency";
