// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type * as monaco from "monaco-editor/esm/vs/editor/editor.api";
import type { ExpressionCatalog } from "../types";
import type { FieldHint } from "./model";

/** What the completion and hover providers know about the project: the server's catalog plus the names of its schema fields and taxonomy labels. */
export type ExprSource = { catalog: ExpressionCatalog | null; fields: FieldHint[]; labels: string[] };

export const EXPR_LANGUAGE = "docintel-expression";

const KEYWORDS = ["and", "or", "not", "in", "if", "else"];

/** One provider serves every editor on the page; each editor registers the source of its own model here. */
const sources = new Map<string, () => ExprSource>();
export function bindSource(modelUri: string, get: () => ExprSource): () => void {
  sources.set(modelUri, get);
  return () => { sources.delete(modelUri); };
}

type StringContext = { re: RegExp; pick: (s: ExprSource) => { value: string; detail: string }[] };
const fieldValues = (s: ExprSource) => s.fields.map((f) => ({ value: f.name, detail: `field, ${f.type}${f.required ? ", required" : ""}` }));
const labelValues = (s: ExprSource) => s.labels.map((l) => ({ value: l, detail: "label" }));

/** Places where a quoted name is expected: the editor then offers the project's field names or labels. */
const STRING_CONTEXTS: StringContext[] = [
  { re: /\b(?:field|conf|missing|is_set)\s*\(\s*["']?[\w.]*$/, pick: fieldValues },
  { re: /\b(?:fields|field_confidence|field_status)\s*\[\s*["']?[\w.]*$/, pick: fieldValues },
  { re: /(?:\blabel\s*(?:==|!=)|\bhas_label\s*\(|\bscores\s*\[|\blabel\s+(?:not\s+)?in\s*[[{][^\]}]*)\s*["']?[\w/-]*$/, pick: labelValues },
];

/** `fields.` followed by a dotted path being typed: the child names of the path so far. */
const FIELD_PATH = /\b(?:fields|field_confidence|field_status)\.([\w.]*)$/;

const DOC = (title: string, type: string, text: string) => ({ value: `**${title}** \`${type}\`\n\n${text}` });

function wordRange(model: monaco.editor.ITextModel, position: monaco.Position, m: typeof monaco): monaco.IRange {
  const w = model.getWordUntilPosition(position);
  return new m.Range(position.lineNumber, w.startColumn, position.lineNumber, w.endColumn);
}

function completions(m: typeof monaco, model: monaco.editor.ITextModel, position: monaco.Position): monaco.languages.CompletionList {
  const source = sources.get(model.uri.toString())?.();
  if (!source) return { suggestions: [] };
  const before = model.getValueInRange({ startLineNumber: 1, startColumn: 1, endLineNumber: position.lineNumber, endColumn: position.column });
  const K = m.languages.CompletionItemKind;

  const quoted = STRING_CONTEXTS.find((c) => c.re.test(before));
  if (quoted) {
    const tail = /["']?[\w./-]*$/.exec(before)?.[0] ?? "";
    const quote = tail.startsWith("\"") || tail.startsWith("'") ? tail[0] : "";
    const line = model.getLineContent(position.lineNumber);
    const closes = quote !== "" && line[position.column - 1] === quote;
    const range = new m.Range(position.lineNumber, position.column - tail.length, position.lineNumber, position.column + (closes ? 1 : 0));
    return {
      suggestions: quoted.pick(source).map((v) => ({
        label: v.value, kind: K.Value, detail: v.detail, range, filterText: `${quote}${v.value}`, insertText: `${quote || "\""}${v.value}${quote || "\""}`,
      })),
    };
  }

  const path = FIELD_PATH.exec(before);
  if (path) {
    const typed = path[1];
    const parent = typed.includes(".") ? typed.slice(0, typed.lastIndexOf(".") + 1) : "";
    const seen = new Set<string>();
    const out: monaco.languages.CompletionItem[] = [];
    for (const f of source.fields) {
      if (!f.name.startsWith(parent)) continue;
      const child = f.name.slice(parent.length).split(".")[0];
      if (!child || seen.has(child)) continue;
      seen.add(child);
      out.push({ label: child, kind: K.Field, detail: `${f.type}${f.required ? ", required" : ""}`, insertText: child, range: wordRange(model, position, m) });
    }
    return { suggestions: out };
  }

  const range = wordRange(model, position, m);
  const cat = source.catalog;
  const out: monaco.languages.CompletionItem[] = [];
  for (const v of cat?.variables ?? []) out.push({ label: v.name, kind: K.Variable, detail: v.type, documentation: v.description, insertText: v.name, range });
  for (const f of source.fields) out.push({ label: `fields.${f.name}`, kind: K.Field, detail: `field, ${f.type}`, documentation: f.required ? "Required field of the project's schema." : "Field of the project's schema.", insertText: `fields.${f.name}`, range });
  for (const fn of cat?.functions ?? []) {
    out.push({
      label: fn.name, kind: K.Function, detail: fn.signature, documentation: fn.description, range,
      insertText: `${fn.name}($0)`, insertTextRules: m.languages.CompletionItemInsertTextRule.InsertAsSnippet,
    });
  }
  for (const k of KEYWORDS) out.push({ label: k, kind: K.Keyword, insertText: k, range, documentation: cat?.operators.find((o) => o.symbol === k)?.description });
  for (const c of cat?.constants ?? []) out.push({ label: c, kind: K.Constant, insertText: c, range });
  for (const op of cat?.operators ?? []) {
    if (KEYWORDS.includes(op.symbol)) continue;
    const ternary = op.symbol.includes(" if ");
    out.push({
      label: ternary ? "if ... else" : op.symbol, kind: K.Operator, detail: op.symbol, documentation: op.description, range, sortText: "z",
      insertText: ternary ? "${1:value} if ${2:condition} else ${3:other}" : op.symbol, insertTextRules: ternary ? m.languages.CompletionItemInsertTextRule.InsertAsSnippet : undefined,
    });
  }
  return { suggestions: out };
}

function hover(m: typeof monaco, model: monaco.editor.ITextModel, position: monaco.Position): monaco.languages.Hover | null {
  const source = sources.get(model.uri.toString())?.();
  const word = model.getWordAtPosition(position);
  if (!source || !word) return null;
  const range = new m.Range(position.lineNumber, word.startColumn, position.lineNumber, word.endColumn);
  const line = model.getLineContent(position.lineNumber);
  const prefix = line.slice(0, word.startColumn - 1);
  const dotted = /\b(fields|field_confidence|field_status)\.((?:[\w]+\.)*)$/.exec(prefix);
  if (dotted) {
    const name = `${dotted[2]}${word.word}`;
    const f = source.fields.find((x) => x.name === name);
    if (f) return { range, contents: [DOC(`${dotted[1]}.${f.name}`, f.type, f.required ? "Required field of the project's schema." : "Field of the project's schema.")] };
  }
  const v = source.catalog?.variables.find((x) => x.name === word.word);
  if (v) return { range, contents: [DOC(v.name, v.type, v.description)] };
  const fn = source.catalog?.functions.find((x) => x.name === word.word);
  if (fn) return { range, contents: [DOC(fn.signature, "function", fn.description)] };
  return null;
}

let registered = false;

/** Defines the language once: tokens (colored by the shared lakehouse theme), brackets, completion and hover. */
export function registerExpressionLanguage(m: typeof monaco): void {
  if (registered) return;
  registered = true;
  m.languages.register({ id: EXPR_LANGUAGE });
  m.languages.setLanguageConfiguration(EXPR_LANGUAGE, {
    brackets: [["(", ")"], ["[", "]"], ["{", "}"]],
    autoClosingPairs: [{ open: "(", close: ")" }, { open: "[", close: "]" }, { open: "{", close: "}" }, { open: "\"", close: "\"", notIn: ["string"] }, { open: "'", close: "'", notIn: ["string"] }],
    surroundingPairs: [{ open: "(", close: ")" }, { open: "[", close: "]" }, { open: "\"", close: "\"" }, { open: "'", close: "'" }],
  });
  // The theme colors the ".sql" token names, so the expression language shares that palette.
  m.languages.setMonarchTokensProvider(EXPR_LANGUAGE, {
    tokenPostfix: ".sql",
    keywords: KEYWORDS.concat(["true", "false", "null", "True", "False", "None"]),
    tokenizer: {
      root: [
        [/[A-Za-z_]\w*(?=\s*\()/, { cases: { "@keywords": "keyword", "@default": "predefined" } }],
        [/[A-Za-z_]\w*/, { cases: { "@keywords": "keyword", "@default": "identifier" } }],
        [/\d+(\.\d+)?/, "number"],
        [/"([^"\\]|\\.)*"/, "string"],
        [/'([^'\\]|\\.)*'/, "string"],
        [/[+\-*/%<>=!]+/, "operator"],
      ],
    },
  });
  m.languages.registerCompletionItemProvider(EXPR_LANGUAGE, {
    triggerCharacters: [".", "(", "[", "\"", "'"],
    provideCompletionItems: (model, position) => completions(m, model, position),
  });
  m.languages.registerHoverProvider(EXPR_LANGUAGE, { provideHover: (model, position) => hover(m, model, position) });
}
