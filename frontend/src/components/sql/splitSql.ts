// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

type SqlStatement = { text: string; start: number; end: number };

/**
 * Splits a script on semicolons that are outside string literals, quoted identifiers and comments.
 * Offsets point at the statement text itself (leading and trailing whitespace excluded); empty statements are dropped.
 * Strings are read like the server reads them: a doubled quote is a quote, and a backslash escapes the next character only for a script that is valid
 * that way alone (`'it\'s'` ends in an open string when a backslash means nothing), so the pieces match what the engine runs.
 */
export function splitSql(sql: string): SqlStatement[] {
  const plain = scan(sql, false);
  if (plain.closed) return plain.out;
  const escaped = scan(sql, true);
  return escaped.closed ? escaped.out : plain.out;
}

function scan(sql: string, backslash: boolean): { out: SqlStatement[]; closed: boolean } {
  const out: SqlStatement[] = [];
  let begin = 0;
  let closed = true;
  const push = (end: number) => {
    const raw = sql.slice(begin, end);
    const text = raw.trim();
    if (text) {
      const start = begin + raw.indexOf(text);
      out.push({ text, start, end: start + text.length });
    }
  };
  for (let i = 0; i < sql.length; i++) {
    const c = sql[i];
    if (c === "'" || c === '"' || c === "`") {
      i++;
      while (i < sql.length && !(sql[i] === c && sql[i + 1] !== c)) {
        if (backslash && c !== "`" && sql[i] === "\\") i += 2;
        else i += sql[i] === c ? 2 : 1;
      }
      if (i >= sql.length) closed = false;
    } else if (c === "-" && sql[i + 1] === "-") {
      while (i < sql.length && sql[i] !== "\n") i++;
    } else if (c === "/" && sql[i + 1] === "*") {
      const close = sql.indexOf("*/", i + 2);
      i = close < 0 ? sql.length : close + 1;
    } else if (c === ";") {
      push(i);
      begin = i + 1;
    }
  }
  push(sql.length);
  return { out, closed };
}

/** The statement the cursor is in, or the nearest one before it. */
export function statementAt(sql: string, offset: number): SqlStatement | null {
  const all = splitSql(sql);
  return all.find((s) => offset >= s.start && offset <= s.end + 1) ?? [...all].reverse().find((s) => s.start <= offset) ?? all[0] ?? null;
}
