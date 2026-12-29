// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

const KEYWORDS = new Set([
  "select", "distinct", "from", "where", "group", "by", "order", "having", "limit", "offset", "join", "inner", "left", "right", "full", "outer", "cross",
  "on", "using", "as", "and", "or", "not", "in", "exists", "between", "like", "ilike", "is", "null", "case", "when", "then", "else", "end", "union", "all",
  "intersect", "except", "with", "asc", "desc", "insert", "into", "values", "update", "set", "delete", "create", "table", "view", "replace", "drop", "alter",
  "if", "over", "partition", "qualify", "true", "false", "explain", "describe", "show", "use",
]);
const BREAK_BEFORE = new Set(["from", "where", "group", "order", "having", "limit", "offset", "union", "intersect", "except", "qualify", "join", "inner", "left", "right", "full", "cross"]);

type Token = { kind: "ws" | "word" | "string" | "comment" | "punct"; text: string };

function tokenize(sql: string): Token[] {
  const out: Token[] = [];
  let i = 0;
  while (i < sql.length) {
    const c = sql[i];
    let j = i + 1;
    if (/\s/.test(c)) { while (j < sql.length && /\s/.test(sql[j])) j++; out.push({ kind: "ws", text: " " }); }
    else if (c === "'" || c === '"' || c === "`") {
      while (j < sql.length && !(sql[j] === c && sql[j + 1] !== c)) j += sql[j] === c ? 2 : 1;
      j = Math.min(sql.length, j + 1);
      out.push({ kind: "string", text: sql.slice(i, j) });
    } else if (c === "-" && sql[i + 1] === "-") {
      while (j < sql.length && sql[j] !== "\n") j++;
      out.push({ kind: "comment", text: sql.slice(i, j) });
    } else if (c === "/" && sql[i + 1] === "*") {
      const close = sql.indexOf("*/", i + 2);
      j = close < 0 ? sql.length : close + 2;
      out.push({ kind: "comment", text: sql.slice(i, j) });
    } else if (/[\w$]/.test(c)) {
      while (j < sql.length && /[\w$.]/.test(sql[j])) j++;
      out.push({ kind: "word", text: sql.slice(i, j) });
    } else out.push({ kind: "punct", text: c });
    i = j;
  }
  return out;
}

/** Light formatter: upper-cases keywords, starts each major clause on its own line and puts top-level select items on separate lines. */
export function formatSql(sql: string): string {
  const tokens = tokenize(sql);
  let out = "";
  let depth = 0;
  let inSelectList = false;
  let prevWord = "";
  const newline = (indent: number) => { out = out.replace(/[ ]+$/, "") + "\n" + "  ".repeat(indent); };
  for (const t of tokens) {
    if (t.kind === "ws") { if (!out.endsWith(" ") && !out.endsWith("\n") && !out.endsWith("(") && out !== "") out += " "; continue; }
    if (t.kind === "comment") { out += (out && !out.endsWith("\n") && !out.endsWith(" ") ? " " : "") + t.text + (t.text.startsWith("--") ? "\n" : " "); continue; }
    if (t.kind === "string") { out += t.text; prevWord = ""; continue; }
    if (t.kind === "punct") {
      if (t.text === "(") depth++;
      else if (t.text === ")") depth = Math.max(0, depth - 1);
      if (t.text === ";") { out = out.replace(/\s+$/, "") + ";\n\n"; depth = 0; inSelectList = false; prevWord = ""; continue; }
      if (t.text === "," && depth === 0 && inSelectList) { out = out.replace(/\s+$/, "") + ","; newline(1); continue; }
      if (t.text === "," || t.text === ")" || t.text === ".") out = out.replace(/ $/, "");
      out += t.text;
      if (t.text === ",") out += " ";
      prevWord = "";
      continue;
    }
    const lower = t.text.toLowerCase();
    const text = KEYWORDS.has(lower) ? t.text.toUpperCase() : t.text;
    const startsLine = depth === 0 && BREAK_BEFORE.has(lower) && !(lower === "join" && ["inner", "left", "right", "full", "cross"].includes(prevWord));
    if (startsLine && out.trim() !== "") { newline(0); inSelectList = false; }
    if (lower === "select" && depth === 0) { inSelectList = true; }
    if (lower === "by" && prevWord === "group") inSelectList = false;
    out += text;
    prevWord = lower;
    if (lower === "select" && depth === 0) { out += " "; }
  }
  return out.replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim() + "\n";
}
