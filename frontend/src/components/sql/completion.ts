// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type * as Monaco from "monaco-editor";
import { api } from "@/app/lib";

export type CatalogColumn = { name: string; type: string };
export type CatalogContext = {
  /** Schema that unqualified table names resolve to. */
  defaultSchema: () => string;
  schemas: () => string[];
  tables: (schema: string) => string[];
  columns: (schema: string, table: string) => Promise<CatalogColumn[]>;
};

const KEYWORDS = [
  "SELECT", "DISTINCT", "FROM", "WHERE", "GROUP BY", "ORDER BY", "HAVING", "LIMIT", "OFFSET", "JOIN", "INNER JOIN",
  "LEFT JOIN", "RIGHT JOIN", "FULL OUTER JOIN", "CROSS JOIN", "ON", "USING", "AS", "AND", "OR", "NOT", "IN", "EXISTS",
  "BETWEEN", "LIKE", "ILIKE", "IS NULL", "IS NOT NULL", "CASE", "WHEN", "THEN", "ELSE", "END", "UNION", "UNION ALL",
  "INTERSECT", "EXCEPT", "WITH", "ASC", "DESC", "INSERT INTO", "VALUES", "UPDATE", "SET", "DELETE FROM",
  "CREATE TABLE", "CREATE VIEW", "CREATE OR REPLACE", "DROP TABLE", "DROP VIEW", "ALTER TABLE", "EXPLAIN", "DESCRIBE",
  "SHOW TABLES", "USE", "OVER", "PARTITION BY", "QUALIFY", "TRUE", "FALSE", "NULL",
];

const FUNCTIONS = [
  "count", "sum", "avg", "min", "max", "coalesce", "nullif", "nvl", "nvl2", "iff", "cast", "try_cast", "round", "floor", "ceil", "abs", "upper", "lower",
  "trim", "length", "substr", "replace", "concat", "concat_ws", "split", "split_part", "regexp_like", "regexp_extract", "regexp_replace", "date_trunc", "date_part",
  "datediff", "date_add", "date_sub", "date_format", "to_date", "to_timestamp", "now", "current_date", "current_timestamp", "current_user", "extract",
  "row_number", "rank", "dense_rank", "lag", "lead", "first_value", "last_value", "collect_list", "collect_set", "string_agg", "array_agg", "median", "stddev",
  "count_if", "size", "explode", "array_contains", "from_json", "get_json_object", "try_divide",
];

/** `secret(scope, key)` is not an AI function (it has no catalog entry): the editor knows it as one suggestion with its rules (docs/secrets.md, "In SQL"). */
const SECRET_DOCUMENTATION = "**secret(scope, key) -> STRING**\n\nThe value of a secret, looked up on the server for you when the statement runs (you need CAN_USE on it). Both arguments must be string "
  + "literals; the scope is `workspace`, `env` or `user`. The result shows `[REDACTED]` wherever the value appears, and the statement keeps the call, never the value. In INSERT, UPDATE, "
  + "MERGE, CREATE TABLE AS and COPY it may be used only inside sha2(), sha1(), md5() or aes_encrypt().\n\n```sql\nSELECT sha2(secret('env', 'api_key'), 256)\n```";

const NOT_ALIASES: Record<string, true> = Object.fromEntries([
  "where", "on", "using", "join", "inner", "left", "right", "full", "cross", "group", "order", "having", "limit",
  "union", "intersect", "except", "qualify", "window", "offset", "natural", "lateral", "set", "values",
].map((k) => [k, true]));

type TableRef = { schema: string | null; table: string; alias: string | null };

const unquote = (s: string) => s.replace(/^"|"$/g, "");

function parseTableRefs(text: string): TableRef[] {
  const refs: TableRef[] = [];
  const re = /\b(?:from|join)\s+("?[\w]+"?(?:\."?[\w]+"?){0,2})(?:\s+(?:as\s+)?("?[A-Za-z_]\w*"?))?/gi;
  for (const m of text.matchAll(re)) {
    const parts = m[1].split(".").map(unquote);
    const alias = m[2] && !(unquote(m[2]).toLowerCase() in NOT_ALIASES) ? unquote(m[2]) : null;
    refs.push({ schema: parts.length > 1 ? parts[parts.length - 2] : null, table: parts[parts.length - 1], alias });
  }
  return refs;
}

function resolve(ctx: CatalogContext, ref: TableRef): { schema: string; table: string } | null {
  const candidates = ref.schema ? [ref.schema] : [ctx.defaultSchema(), ...ctx.schemas()];
  for (const schema of candidates) {
    const table = ctx.tables(schema).find((t) => t.toLowerCase() === ref.table.toLowerCase());
    if (table) return { schema, table };
  }
  return null;
}

/** An AI function callable in SQL (`ai_extract`, `ai_query`, ...), as GET /api/sql/ai-functions describes it. */
export type AiFunction = {
  name: string; kind: string; signature: string; returns: string; summary: string; detail: string; examples: string[]; uses_model: boolean; on_error: string; table: boolean; snippet: string;
  params: { name: string; type: string; summary: string; optional: boolean }[];
};

let aiFunctions: Promise<AiFunction[]> | null = null;
/** The catalog is fetched once; a failed fetch leaves the editor without these suggestions and is retried on the next request. */
function loadAiFunctions(): Promise<AiFunction[]> {
  aiFunctions ??= api<{ items: AiFunction[] }>("/api/sql/ai-functions", { quiet: true }).then((r) => r.items).catch(() => { aiFunctions = null; return []; });
  return aiFunctions;
}

function aiDocumentation(f: AiFunction): string {
  return `**${f.signature}**\n\n${f.summary}\n\n${f.detail}\n\n${f.examples.map((e) => "```sql\n" + e + "\n```").join("\n")}`;
}

/** The function call the cursor is inside and which argument it is at, from the text before the cursor (strings and comments skipped). */
function enclosingCall(text: string): { name: string; arg: number } | null {
  const stack: { name: string; arg: number }[] = [];
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === "'") { i = text.indexOf("'", i + 1); while (i >= 0 && text[i + 1] === "'") i = text.indexOf("'", i + 2); if (i < 0) return null; continue; }
    if (c === "-" && text[i + 1] === "-") { i = text.indexOf("\n", i); if (i < 0) return null; continue; }
    if (c === "/" && text[i + 1] === "*") { i = text.indexOf("*/", i + 2); if (i < 0) return null; i++; continue; }
    if (c === "(") stack.push({ name: /([A-Za-z_]\w*)\s*$/.exec(text.slice(0, i))?.[1]?.toLowerCase() ?? "", arg: 0 });
    else if (c === ")") stack.pop();
    else if (c === "," && stack.length > 0) stack[stack.length - 1].arg++;
  }
  return stack.length > 0 ? stack[stack.length - 1] : null;
}

export function registerSqlCompletion(monaco: typeof Monaco, ctx: CatalogContext): Monaco.IDisposable {
  const K = monaco.languages.CompletionItemKind;

  async function columnItems(refs: TableRef[], range: Monaco.IRange, withTable: boolean): Promise<Monaco.languages.CompletionItem[]> {
    const items: Monaco.languages.CompletionItem[] = [];
    for (const ref of refs) {
      const hit = resolve(ctx, ref);
      if (!hit) continue;
      for (const c of await ctx.columns(hit.schema, hit.table)) {
        items.push({ label: c.name, kind: K.Field, insertText: c.name, detail: withTable ? `${hit.table} · ${c.type}` : c.type, range, sortText: "0" + c.name });
      }
    }
    return items;
  }

  const completion = monaco.languages.registerCompletionItemProvider("sql", {
    triggerCharacters: ["."],
    async provideCompletionItems(model, position) {
      const word = model.getWordUntilPosition(position);
      const range = { startLineNumber: position.lineNumber, endLineNumber: position.lineNumber, startColumn: word.startColumn, endColumn: word.endColumn };
      const prefix = model.getValueInRange({ startLineNumber: position.lineNumber, startColumn: 1, endLineNumber: position.lineNumber, endColumn: word.startColumn });
      const refs = parseTableRefs(model.getValue());

      const qualifier = /("?[A-Za-z_]\w*"?)\.$/.exec(prefix)?.[1];
      if (qualifier) {
        const q = unquote(qualifier).toLowerCase();
        const schema = ctx.schemas().find((s) => s.toLowerCase() === q);
        if (schema) {
          return { suggestions: ctx.tables(schema).map((t) => ({ label: t, kind: K.Struct, insertText: t, detail: schema, range })) };
        }
        const matching = refs.filter((r) => (r.alias ?? r.table).toLowerCase() === q || r.table.toLowerCase() === q);
        return { suggestions: await columnItems(matching, range, false) };
      }

      const defaultSchema = ctx.defaultSchema();
      const aiItems = (await loadAiFunctions()).map((f) => ({
        label: f.name, kind: K.Function, detail: f.signature, documentation: { value: aiDocumentation(f) }, range, sortText: "4a" + f.name,
        insertText: f.snippet || `${f.name}(${f.params.filter((p) => !p.optional).map((p, i) => `\${${i + 1}:${p.name}}`).join(", ")})`,
        insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet,
      }));
      const suggestions: Monaco.languages.CompletionItem[] = [
        ...(await columnItems(refs, range, refs.length > 1)),
        ...ctx.tables(defaultSchema).map((t) => ({ label: t, kind: K.Struct, insertText: t, detail: defaultSchema, range, sortText: "1" + t })),
        ...ctx.schemas().map((s) => ({ label: s, kind: K.Module, insertText: s, detail: "schema", range, sortText: "2" + s })),
        ...ctx.schemas().filter((s) => s !== defaultSchema).flatMap((s) =>
          ctx.tables(s).map((t) => ({ label: `${s}.${t}`, kind: K.Struct, insertText: `${s}.${t}`, detail: "table", range, sortText: "3" + s + t }))),
        ...aiItems,
        { label: "secret", kind: K.Function, detail: "secret(scope, key) -> STRING", documentation: { value: SECRET_DOCUMENTATION }, range, sortText: "4asecret",
          insertText: "secret('${1|workspace,env,user|}', '${2:name}')", insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet },
        ...FUNCTIONS.map((f) => ({ label: f, kind: K.Function, insertText: `${f}($0)`, insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet, range, sortText: "4" + f })),
        ...KEYWORDS.map((k) => ({ label: k, kind: K.Keyword, insertText: k, range, sortText: "5" + k })),
      ];
      return { suggestions };
    },
  });
  const signatures = monaco.languages.registerSignatureHelpProvider("sql", {
    signatureHelpTriggerCharacters: ["(", ","],
    async provideSignatureHelp(model, position) {
      const call = enclosingCall(model.getValueInRange({ startLineNumber: 1, startColumn: 1, endLineNumber: position.lineNumber, endColumn: position.column }));
      const fn = call && (await loadAiFunctions()).find((f) => f.name === call.name);
      if (!call || !fn) return null;
      let from = fn.name.length + 1;
      const parameters = fn.params.map((p) => {
        const start = fn.signature.indexOf(p.name, from);
        from = start + p.name.length;
        return { label: [start, start + p.name.length] as [number, number], documentation: { value: `\`${p.type}\`${p.optional ? " (optional)" : ""}. ${p.summary}` } };
      });
      return { value: { signatures: [{ label: fn.signature, documentation: { value: aiDocumentation(fn) }, parameters }], activeSignature: 0, activeParameter: Math.min(call.arg, fn.params.length - 1) }, dispose() {} };
    },
  });
  return { dispose() { completion.dispose(); signatures.dispose(); } };
}
