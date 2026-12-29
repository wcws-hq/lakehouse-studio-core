// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * A parsed table holds every cell as text. A spreadsheet should hold numbers and dates as typed cells, so the export finds columns whose
 * filled cells all read as one type and gives them a SQL type name plus a canonical text ("$1,440.50" becomes "1440.50"). The server turns
 * that into a number or date cell. A column with any other cell stays text, exactly as the parser read it.
 */
export type ColumnKind = { type: "BIGINT" | "DECIMAL" | "DATE"; values: (string | null)[] };

const CURRENCY = String.raw`(?:[$€£¥₹]|USD|EUR|GBP|JPY|INR|CAD|AUD|CHF)`;
const US_NUMBER = new RegExp(String.raw`^(\()?\s*([-+−])?\s*${CURRENCY}?\s*([-+−])?\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*${CURRENCY}?\s*(\))?$`, "i");
const EU_NUMBER = new RegExp(String.raw`^(\()?\s*([-+−])?\s*${CURRENCY}?\s*([-+−])?\s*(\d{1,3}(?:\.\d{3})+|\d+),(\d+)\s*${CURRENCY}?\s*(\))?$`, "i");
const MAX_DIGITS = 15; // a spreadsheet cell keeps 15 significant digits

/** The plain decimal text of a number written with the given separators, or null when the text is not a number. */
function number(text: string, pattern: RegExp, group: string): string | null {
  const m = pattern.exec(text);
  if (!m || (m[1] === "(") !== (m[6] === ")")) return null;
  const whole = m[4].split(group).join("");
  const digits = whole + (m[5] ?? "");
  if (digits.length > MAX_DIGITS || (whole.length > 1 && whole.startsWith("0"))) return null; // identifiers such as 007 stay text
  const negative = m[1] === "(" || m[2] === "-" || m[2] === "−" || m[3] === "-" || m[3] === "−";
  return `${negative ? "-" : ""}${whole}${m[5] ? `.${m[5]}` : ""}`;
}

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$/;
const NAMED_DATE = /^(?:(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})|([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4}))$/;
const NUMERIC_DATE = /^(\d{1,2})[/.](\d{1,2})[/.](\d{4})$/;

const iso = (y: number, m: number, d: number): string | null => {
  const at = new Date(Date.UTC(y, m - 1, d));
  return y >= 1900 && at.getUTCFullYear() === y && at.getUTCMonth() === m - 1 && at.getUTCDate() === d ? at.toISOString().slice(0, 10) : null;
};

/** The ISO date of a date written as ISO, with a month name, or day first or month first (`order` settles the numeric ones). */
function date(text: string, order: "dmy" | "mdy" | null): string | null {
  let m = ISO_DATE.exec(text);
  if (m) return iso(+m[1], +m[2], +m[3]);
  m = NAMED_DATE.exec(text);
  if (m) {
    const month = MONTHS.indexOf((m[2] ?? m[4]).slice(0, 3).toLowerCase()) + 1;
    return month ? iso(+m[3] || +m[6], month, +(m[1] ?? m[5])) : null;
  }
  m = NUMERIC_DATE.exec(text);
  if (!m || !order) return null;
  return order === "dmy" ? iso(+m[3], +m[2], +m[1]) : iso(+m[3], +m[1], +m[2]);
}

/** Day first or month first for the numeric dates of one column: decided by a part above 12, unknown when every date could be both. */
function dateOrder(cells: string[]): "dmy" | "mdy" | null {
  let dmy = false;
  let mdy = false;
  for (const c of cells) {
    const m = NUMERIC_DATE.exec(c);
    if (!m) continue;
    if (+m[1] > 12) dmy = true;
    if (+m[2] > 12) mdy = true;
  }
  if (dmy === mdy) return mdy ? null : "mdy";
  return dmy ? "dmy" : "mdy";
}

/** One column's type and canonical values (empty cells stay null), or null when the column holds anything but one kind of number or date. */
export function columnKind(column: readonly string[]): ColumnKind | null {
  const cells = column.map((c) => c.trim());
  const filled = cells.filter(Boolean);
  if (filled.length === 0) return null;
  const parse = (convert: (t: string) => string | null): (string | null)[] | null => {
    const out: (string | null)[] = [];
    for (const c of cells) {
      if (!c) { out.push(null); continue; }
      const v = convert(c);
      if (v === null) return null;
      out.push(v);
    }
    return out;
  };
  const order = dateOrder(filled);
  const dates = parse((t) => date(t, order));
  if (dates) return { type: "DATE", values: dates };
  const numbers = parse((t) => number(t, US_NUMBER, ",")) ?? parse((t) => number(t, EU_NUMBER, "."));
  if (!numbers) return null;
  return { type: numbers.every((v) => v === null || !v.includes(".")) ? "BIGINT" : "DECIMAL", values: numbers };
}
