// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { newField } from "../starters";
import type { ExtractionSchema, FieldSpec, FieldType } from "../types";
import { IDENT, MAX_DEPTH, uniqueName } from "./fieldModel";

/** The outcome of reading a JSON Schema: the extraction schema, and one line for everything that had no equivalent. */
export type ImportResult = { schema: ExtractionSchema; unmapped: string[] };

type Json = Record<string, unknown>;

const isObject = (v: unknown): v is Json => v !== null && typeof v === "object" && !Array.isArray(v);

/** Keywords that carry no extraction meaning. They are dropped without a message. */
const SILENT = new Set(["$schema", "$id", "$comment", "title", "additionalProperties", "$defs", "definitions", "nullable", "default", "readOnly", "writeOnly", "deprecated"]);
/** Keywords the mapping reads. */
const READ = new Set(["type", "format", "enum", "const", "pattern", "minLength", "maxLength", "minimum", "maximum", "items", "properties", "required", "description", "examples", "example", "$ref", "anyOf", "oneOf"]);

class Reader {
  readonly unmapped: string[] = [];
  constructor(private readonly root: Json) {}

  note(path: string, message: string) { this.unmapped.push(`${path || "(root)"}: ${message}`); }

  /** Follows `#/$defs/Name` and `#/definitions/Name` references; a reference cycle stops the walk. */
  resolve(node: Json, path: string, seen: string[]): Json | null {
    const ref = node.$ref;
    if (typeof ref !== "string") return node;
    const m = /^#\/(\$defs|definitions)\/(.+)$/.exec(ref);
    const target = m && isObject(this.root[m[1]]) ? (this.root[m[1]] as Json)[decodeURIComponent(m[2])] : undefined;
    if (!isObject(target)) { this.note(path, `the reference ${ref} could not be resolved`); return null; }
    if (seen.includes(ref)) { this.note(path, `the reference ${ref} is recursive and was cut off`); return null; }
    seen.push(ref);
    const merged: Json = { ...target, ...node };
    delete merged.$ref;
    return this.resolve(merged, path, seen);
  }

  /** `["string", "null"]` and `anyOf: [{...}, {type: "null"}]` mean an optional value of the other type. */
  simplify(node: Json, path: string): Json {
    let out = node;
    if (Array.isArray(out.type)) {
      const kinds = out.type.filter((t) => t !== "null");
      if (kinds.length > 1) this.note(path, `the types ${kinds.join(", ")} were reduced to ${String(kinds[0])}`);
      out = { ...out, type: kinds[0] ?? "string" };
    }
    for (const key of ["anyOf", "oneOf"] as const) {
      const alts = out[key];
      if (!Array.isArray(alts)) continue;
      const real = alts.filter((a): a is Json => isObject(a) && a.type !== "null");
      if (real.length === 0) continue;
      if (real.length > 1) this.note(path, `${key} has ${real.length} alternatives; the first one was used`);
      const rest: Json = { ...out };
      delete rest[key];
      out = { ...real[0], ...rest };
    }
    return out;
  }

  field(rawName: string, node: Json, required: boolean, siblings: string[], path: string, depth: number): FieldSpec | null {
    const resolved = this.resolve(node, path, []);
    if (!resolved) return null;
    const s = this.simplify(resolved, path);
    for (const key of Object.keys(s)) if (!READ.has(key) && !SILENT.has(key)) this.note(path, `${key} has no equivalent and was ignored`);

    const name = IDENT.test(rawName) && !siblings.includes(rawName) ? rawName : uniqueName(rawName, siblings);
    if (name !== rawName) this.note(path, `the name was changed to ${name}`);
    const description = typeof s.description === "string" ? s.description : typeof s.title === "string" ? s.title : "";
    const examples = Array.isArray(s.examples) ? s.examples : s.example !== undefined ? [s.example] : [];
    const base = { description, required, examples: examples.filter((e) => e === null || typeof e !== "object") };
    if (examples.some((e) => e !== null && typeof e === "object")) this.note(path, "object examples were left out");

    const patch = (extra: Partial<FieldSpec>) => newField(name, { ...base, ...extra });

    if (Array.isArray(s.enum) || s.const !== undefined) {
      const values = (Array.isArray(s.enum) ? s.enum : [s.const]).filter((v) => v !== null).map(String);
      if (s.type && s.type !== "string") this.note(path, `the ${String(s.type)} values were kept as text in an enum`);
      return patch({ type: "enum", enum: values });
    }

    switch (s.type) {
      case "object": {
        const props = isObject(s.properties) ? s.properties : null;
        if (!props || Object.keys(props).length === 0) { this.note(path, "an object without properties was read as text"); return patch({ type: "string" }); }
        const keys = Object.keys(props);
        if (keys.length === 2 && keys.includes("amount") && keys.includes("currency")) return patch({ type: "currency" });
        if (depth >= MAX_DEPTH) { this.note(path, `nesting deeper than ${MAX_DEPTH} levels was read as text`); return patch({ type: "string" }); }
        return patch({ type: "object", fields: this.fields(props, Array.isArray(s.required) ? s.required.map(String) : [], path, depth + 1) });
      }
      case "array": {
        const items = isObject(s.items) ? this.resolve(s.items, `${path}[]`, []) : null;
        const inner = items ? this.simplify(items, `${path}[]`) : null;
        if (!inner) { if (s.items !== undefined) this.note(path, "the items could not be read; they were taken as text"); else this.note(path, "no items were declared; they were taken as text"); return patch({ type: "array", item_type: "string" }); }
        for (const key of ["minItems", "maxItems", "uniqueItems", "contains", "prefixItems"]) if (key in s) this.note(path, `${key} has no equivalent and was ignored`);
        if (inner.type === "object" && isObject(inner.properties) && Object.keys(inner.properties).length > 0) {
          if (depth >= MAX_DEPTH) { this.note(path, `nesting deeper than ${MAX_DEPTH} levels was read as a list of text`); return patch({ type: "array", item_type: "string" }); }
          return patch({ type: "array", item_type: null, fields: this.fields(inner.properties, Array.isArray(inner.required) ? inner.required.map(String) : [], `${path}[]`, depth + 1) });
        }
        const kind = scalarType(inner);
        if (!kind) { this.note(path, "the item type has no equivalent; items were taken as text"); return patch({ type: "array", item_type: "string" }); }
        if (Array.isArray(inner.enum)) this.note(path, "allowed values of the items were not kept");
        return patch({ type: "array", item_type: kind === "enum" ? "string" : kind });
      }
      default: {
        const kind = scalarType(s);
        if (!kind) { this.note(path, `the type ${String(s.type ?? "(none)")} was read as text`); return patch({ type: "string" }); }
        const num = (v: unknown) => (typeof v === "number" ? v : null);
        const extra: Partial<FieldSpec> = { type: kind };
        if (kind === "string") {
          if (typeof s.pattern === "string") extra.pattern = s.pattern;
          extra.min_length = num(s.minLength);
          extra.max_length = num(s.maxLength);
          if (typeof s.format === "string" && !["date", "date-time"].includes(s.format)) this.note(path, `format ${s.format} was not kept`);
        }
        if (kind === "number" || kind === "integer") {
          extra.minimum = num(s.minimum);
          extra.maximum = num(s.maximum);
          for (const key of ["exclusiveMinimum", "exclusiveMaximum", "multipleOf"]) if (key in s) this.note(path, `${key} has no equivalent and was ignored`);
        }
        return patch(extra);
      }
    }
  }

  fields(props: Json, required: string[], path: string, depth: number): FieldSpec[] {
    const out: FieldSpec[] = [];
    const taken: string[] = [];
    for (const [key, value] of Object.entries(props)) {
      if (!isObject(value)) { this.note(`${path}${path ? "." : ""}${key}`, "this property is not a schema object and was skipped"); continue; }
      const f = this.field(key, value, required.includes(key), taken, `${path}${path ? "." : ""}${key}`, depth);
      if (f) { out.push(f); taken.push(f.name); }
    }
    return out;
  }
}

/** The extraction type a scalar JSON Schema node stands for, or null when there is none. */
function scalarType(s: Json): FieldType | null {
  switch (s.type) {
    case "string": return s.format === "date" || s.format === "date-time" ? "date" : "string";
    case "number": return "number";
    case "integer": return "integer";
    case "boolean": return "boolean";
    default: return null;
  }
}

/**
 * Reads JSON Schema text (draft 7 up to 2020-12) into an extraction schema: `properties` become fields, `required` marks them, `type`, `format: date`,
 * `enum`, `pattern`, `minLength`, `maxLength`, `minimum`, `maximum`, `items`, nested objects, `description`, `examples` and `$ref` into `$defs` are mapped.
 * Throws an Error with a message for a person when the text is not JSON or not an object schema.
 */
export function importJsonSchema(text: string): ImportResult {
  let parsed: unknown;
  try { parsed = JSON.parse(text); } catch (e) { throw new Error(`This is not valid JSON: ${(e as Error).message}`); }
  if (!isObject(parsed)) throw new Error("A JSON Schema is a JSON object.");
  const reader = new Reader(parsed);
  const top = reader.resolve(parsed, "", []);
  const root = top ? reader.simplify(top, "") : null;
  if (!root || !isObject(root.properties) || Object.keys(root.properties).length === 0) {
    throw new Error('The top level must be an object with "properties", one for each field to extract.');
  }
  for (const key of Object.keys(root)) if (!READ.has(key) && !SILENT.has(key)) reader.note("", `${key} has no equivalent and was ignored`);
  const fields = reader.fields(root.properties, Array.isArray(root.required) ? root.required.map(String) : [], "", 0);
  if (fields.length === 0) throw new Error("None of the properties could be read as fields.");
  const idTail = typeof root.$id === "string" ? root.$id.split("/").pop()?.replace(/\.json$/, "") : undefined;
  const title = typeof root.title === "string" ? root.title : idTail;
  const schema: ExtractionSchema = {
    name: title ? uniqueName(title.toLowerCase(), []) : "imported_schema",
    description: typeof root.description === "string" ? root.description : "",
    instructions: "", strict: true, fields,
  };
  return { schema, unmapped: reader.unmapped };
}
