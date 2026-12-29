// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

const KEYWORDS = [
  "select", "distinct", "from", "where", "group by", "order by", "having", "limit", "offset", "join", "inner join", "left join",
  "right join", "full outer join", "full join", "cross join", "left outer join", "right outer join", "on", "using", "as", "and", "or",
  "not", "in", "exists", "between", "like", "ilike", "is null", "is not null", "case", "when", "then", "else", "end", "union all",
  "union", "intersect", "except", "with", "asc", "desc", "insert into", "values", "update", "set", "delete from", "create table",
  "create or replace", "create view", "drop table", "drop view", "over", "partition by", "qualify", "null", "true", "false",
];
const BREAK_BEFORE = ["select", "from", "where", "group by", "order by", "having", "limit", "offset", "join", "inner join", "left join",
  "right join", "full outer join", "full join", "cross join", "left outer join", "right outer join", "union all", "union", "intersect", "except", "qualify", "values"];

const TOKEN = /('(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\/\*[\s\S]*?\*\/)/;

/** Light SQL formatter: upper-cases keywords and starts each major clause on its own line. Strings and comments are untouched. */
export function formatSql(sql: string): string {
  const parts = sql.split(TOKEN);
  const kw = [...KEYWORDS].sort((a, b) => b.length - a.length).map((k) => k.replace(/ /g, "\\s+"));
  const kwRe = new RegExp(`\\b(${kw.join("|")})\\b`, "gi");
  const brk = new Set(BREAK_BEFORE);
  const out = parts.map((p, i) => {
    if (i % 2 === 1) return p;
    return p.replace(kwRe, (m) => {
      const norm = m.toLowerCase().replace(/\s+/g, " ");
      return (brk.has(norm) ? "\n" : "") + norm.toUpperCase();
    });
  }).join("");
  return out.replace(/[ \t]+\n/g, "\n").replace(/\n{2,}/g, "\n").replace(/^\n+/, "").split("\n").map((l, i) => (i === 0 ? l.trimStart() : l.trim())).join("\n").trimEnd();
}
