// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { newField } from "../starters";
import type { ExtractionSchema, FieldSpec, FieldType, RuleSpec } from "../types";

/** The identifier rule of models.py (`IDENT`): letters, digits and underscores, starting with a letter or underscore, at most 64 characters. */
export const IDENT = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;

/** Deepest level a field can sit at (top level fields are level 0, their children level 1). A field at this level cannot hold children. */
export const MAX_DEPTH = 3;

/** Where a field sits in the tree: the index at every level, `[2, 0]` is the first child of the third field. */
export type FieldPath = number[];
export const pathKey = (p: FieldPath) => p.join(".");
export const sameParent = (a: FieldPath, b: FieldPath) => a.length === b.length && a.slice(0, -1).every((v, i) => v === b[i]);

export const SCALAR_TYPES: FieldType[] = ["string", "number", "integer", "boolean", "date", "enum", "currency"];

/** What a field with children holds: an object's properties, or the columns of an array of objects. */
export function hasChildren(f: Pick<FieldSpec, "type" | "item_type">): boolean {
  return f.type === "object" || (f.type === "array" && f.item_type === null);
}

// ---------------------------------------------------------------- normalizing

/** A field with every key present, in the order the server stores them so an edit that is undone leaves no difference. The JSON tab can leave keys out; the visual editor always writes complete fields. */
function normalizeField(f: Partial<FieldSpec>): FieldSpec {
  const base = newField(typeof f.name === "string" ? f.name : "", f);
  return { ...base, examples: f.examples ?? [], aliases: f.aliases ?? [], rules: f.rules ?? [], fields: (f.fields ?? []).map(normalizeField), enum: f.enum ?? null };
}

export function normalizeSchema(body: Partial<ExtractionSchema>): ExtractionSchema {
  return {
    name: body.name ?? "", description: body.description ?? "", instructions: body.instructions ?? "",
    fields: (body.fields ?? []).map(normalizeField), strict: body.strict ?? true,
  };
}

export function newRule(kind: RuleSpec["kind"]): RuleSpec {
  switch (kind) {
    case "regex": return { kind, pattern: "", group: null, flags: "", occurrence: 1, confidence: 0.9 };
    case "anchor": return { kind, labels: [], take: "rest_of_line", occurrence: 1, confidence: 0.9 };
    case "key_value": return { kind, labels: [], occurrence: 1, confidence: 0.9 };
    case "table_cell": return { kind, row_label: "", column: "", confidence: 0.9 };
    case "table_column": return { kind, columns: {}, min_match: 0.6, confidence: 0.9 };
  }
}

// ---------------------------------------------------------------- tree operations (immutable)

function editList(fields: FieldSpec[], parent: FieldPath, fn: (list: FieldSpec[]) => FieldSpec[]): FieldSpec[] {
  if (parent.length === 0) return fn(fields);
  const [i, ...rest] = parent;
  return fields.map((f, k) => (k === i ? { ...f, fields: editList(f.fields, rest, fn) } : f));
}

export function listAt(s: ExtractionSchema, parent: FieldPath): FieldSpec[] {
  let list = s.fields;
  for (const i of parent) list = list[i]?.fields ?? [];
  return list;
}

export function getField(s: ExtractionSchema, path: FieldPath): FieldSpec | null {
  if (path.length === 0) return null;
  return listAt(s, path.slice(0, -1))[path[path.length - 1]] ?? null;
}

export function patchField(s: ExtractionSchema, path: FieldPath, patch: Partial<FieldSpec>): ExtractionSchema {
  const at = path[path.length - 1];
  return { ...s, fields: editList(s.fields, path.slice(0, -1), (l) => l.map((f, i) => (i === at ? { ...f, ...patch } : f))) };
}

export function insertField(s: ExtractionSchema, parent: FieldPath, field: FieldSpec, at?: number): ExtractionSchema {
  return { ...s, fields: editList(s.fields, parent, (l) => { const n = [...l]; n.splice(at ?? n.length, 0, field); return n; }) };
}

export function removeField(s: ExtractionSchema, path: FieldPath): ExtractionSchema {
  const at = path[path.length - 1];
  return { ...s, fields: editList(s.fields, path.slice(0, -1), (l) => l.filter((_, i) => i !== at)) };
}

export function moveField(s: ExtractionSchema, path: FieldPath, to: number): ExtractionSchema {
  const from = path[path.length - 1];
  return {
    ...s, fields: editList(s.fields, path.slice(0, -1), (l) => {
      const n = [...l];
      const [item] = n.splice(from, 1);
      n.splice(Math.max(0, Math.min(to, n.length)), 0, item);
      return n;
    }),
  };
}

/** Names that are free among the siblings: `base`, then `base_2`, `base_3`. */
export function uniqueName(base: string, taken: Iterable<string>): string {
  const used = new Set(taken);
  let clean = base.replace(/[^A-Za-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
  if (!clean || !/^[A-Za-z_]/.test(clean)) clean = `field_${clean}`.replace(/_$/, "");
  clean = clean.slice(0, 56);
  if (!used.has(clean)) return clean;
  for (let n = 2; ; n++) if (!used.has(`${clean}_${n}`)) return `${clean}_${n}`;
}

/** A copy of a field (children and rules included) under a free name. */
export function duplicateOf(f: FieldSpec, siblings: FieldSpec[]): FieldSpec {
  return { ...structuredClone(f), name: uniqueName(`${f.name || "field"}_copy`, siblings.map((x) => x.name)) };
}

/** Changing a type keeps what still applies and drops what no longer does, so the stored JSON never carries stale constraints. */
export function retype(f: FieldSpec, type: FieldType): FieldSpec {
  const next: FieldSpec = { ...f, type };
  if (type !== "enum" && type !== "string") next.enum = null;
  if (type === "enum" && !next.enum) next.enum = [];
  if (type !== "string" && type !== "enum") { next.pattern = null; next.min_length = null; next.max_length = null; }
  if (type !== "number" && type !== "integer" && type !== "currency") { next.minimum = null; next.maximum = null; }
  if (type !== "currency") next.currency = null;
  if (type !== "date") next.date_order = "auto";
  if (type === "array") { next.item_type = f.item_type ?? (f.fields.length > 0 ? null : "string"); if (next.item_type !== null) next.fields = []; }
  else { next.item_type = null; }
  if (type !== "array" && type !== "object") next.fields = [];
  if (type === "object" && next.fields.length === 0) next.fields = [newField("property_1")];
  next.rules = next.rules.filter((r) => ruleAllowed(next, r.kind));
  return next;
}

/** Which rule kinds make sense for a field: tables fill arrays of objects, the other kinds read one value. */
export function ruleAllowed(f: Pick<FieldSpec, "type" | "item_type">, kind: RuleSpec["kind"]): boolean {
  if (f.type === "object") return false;
  if (f.type === "array") return kind === "table_column" && f.item_type === null;
  return kind !== "table_column";
}

// ---------------------------------------------------------------- regular expressions

/** Python patterns differ from JavaScript in a few places. This turns the common differences into their JavaScript form so the live tester can run them. */
export function toJsRegex(pattern: string, flags = ""): { re: RegExp | null; error: string | null; translated: boolean } {
  let src = pattern;
  let fl = flags.replace(/[^ims]/g, "");
  const inline = /^\(\?([aiLmsux]+)\)/.exec(src);
  if (inline) { src = src.slice(inline[0].length); fl += inline[1].replace(/[^ims]/g, ""); }
  const translated = src.replace(/\(\?P</g, "(?<").replace(/\(\?P=(\w+)\)/g, "\\k<$1>").replace(/\\A/g, "(?<![\\s\\S])").replace(/\\Z/g, "(?![\\s\\S])");
  fl = [...new Set(fl)].join("");
  try {
    return { re: new RegExp(translated, fl), error: null, translated: translated !== pattern || !!inline };
  } catch (e) {
    return { re: null, error: (e as Error).message.replace(/^Invalid regular expression: /, ""), translated: false };
  }
}

// ---------------------------------------------------------------- validation hints

export type Issue = { level: "err" | "warn"; message: string };

const regexWarning = (what: string, pattern: string, flags?: string): Issue | null => {
  const r = toJsRegex(pattern, flags);
  return r.error ? { level: "warn", message: `${what} is not valid in the browser's regular expression syntax (${r.error}). It may still be valid for the server, which uses Python syntax.` } : null;
};

/** Problems with one field, from the inputs alone. Errors block saving on the server; warnings are advice. */
function fieldIssues(f: FieldSpec, siblings: FieldSpec[], isColumn: boolean): Issue[] {
  const out: Issue[] = [];
  if (!f.name) out.push({ level: "err", message: "A field needs a name." });
  else if (!IDENT.test(f.name)) out.push({ level: "err", message: "Use letters, digits and underscores, start with a letter, at most 64 characters." });
  if (f.name && siblings.filter((s) => s.name === f.name).length > 1) out.push({ level: "err", message: `Another field is also named ${f.name}. Names must be unique.` });
  if (f.type === "enum" && (f.enum ?? []).length === 0) out.push({ level: "err", message: "An enum needs at least one allowed value." });
  if (f.enum && new Set(f.enum).size !== f.enum.length) out.push({ level: "warn", message: "The allowed values contain duplicates." });
  if (f.pattern) { const w = regexWarning("The pattern", f.pattern); if (w) out.push(w); }
  if (f.min_length != null && f.max_length != null && f.min_length > f.max_length) out.push({ level: "err", message: "The minimum length is greater than the maximum length." });
  if (f.minimum != null && f.maximum != null && f.minimum > f.maximum) out.push({ level: "err", message: "The minimum is greater than the maximum." });
  if (f.type === "currency" && f.currency && !/^[A-Za-z]{3}$/.test(f.currency)) out.push({ level: "warn", message: "A currency code has three letters, for example USD." });
  if (f.type === "object" && f.fields.length === 0) out.push({ level: "err", message: "An object needs at least one property." });
  if (f.type === "array" && f.item_type === null && f.fields.length === 0) out.push({ level: "warn", message: "An array of objects needs at least one column." });
  if (f.type === "array" && f.item_type === "array") out.push({ level: "warn", message: "Arrays of arrays are not supported; choose a scalar type or objects." });
  f.rules.forEach((r, i) => {
    const tag = `Rule ${i + 1} (${r.kind})`;
    if (r.kind === "regex") {
      if (!r.pattern) out.push({ level: "err", message: `${tag} has no pattern.` });
      else { const w = regexWarning(`${tag} pattern`, r.pattern, r.flags); if (w) out.push(w); }
    }
    if ((r.kind === "anchor" || r.kind === "key_value") && (r.labels ?? []).length === 0) out.push({ level: "err", message: `${tag} needs at least one label to look for.` });
    if (r.kind === "table_cell" && (!r.row_label || !r.column)) out.push({ level: "err", message: `${tag} needs a row label and a column header.` });
    if (r.kind === "table_column" && Object.keys(r.columns ?? {}).length === 0) out.push({ level: "err", message: `${tag} needs at least one column mapping.` });
    if (!ruleAllowed(f, r.kind) && f.type !== "object") out.push({ level: "warn", message: `${tag} does not apply to a field of type ${f.type}.` });
  });
  if (isColumn && f.rules.length > 0) out.push({ level: "warn", message: "Rules on a column are not used; the array's table_column rule fills columns." });
  return out;
}

/** Issues of every field, keyed by `pathKey`. */
export function schemaIssues(s: ExtractionSchema): Map<string, Issue[]> {
  const map = new Map<string, Issue[]>();
  const walk = (list: FieldSpec[], parent: FieldPath, column: boolean) => {
    list.forEach((f, i) => {
      const path = [...parent, i];
      const issues = fieldIssues(f, list, column);
      if (issues.length) map.set(pathKey(path), issues);
      if (f.fields.length) walk(f.fields, path, f.type === "array");
    });
  };
  walk(s.fields, [], false);
  return map;
}

type SchemaStats = { fields: number; required: number; rules: number; errors: number; warnings: number };

export function schemaStats(s: ExtractionSchema, issues: Map<string, Issue[]>): SchemaStats {
  const st: SchemaStats = { fields: 0, required: 0, rules: 0, errors: 0, warnings: 0 };
  const walk = (list: FieldSpec[]) => list.forEach((f) => { st.fields++; if (f.required) st.required++; st.rules += f.rules.length; walk(f.fields); });
  walk(s.fields);
  for (const list of issues.values()) for (const i of list) { if (i.level === "err") st.errors++; else st.warnings++; }
  return st;
}

/** Examples are stored typed (a number stays a number); the chips edit them as text. */
export function parseExample(type: FieldType, text: string): unknown {
  if ((type === "number" || type === "integer") && text.trim() !== "" && Number.isFinite(Number(text))) return Number(text);
  if (type === "boolean" && (text === "true" || text === "false")) return text === "true";
  return text;
}
