// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

type Schema = { type?: string | string[]; properties?: Record<string, Schema>; default?: unknown; enum?: unknown[] };

function sample(s: Schema): unknown {
  if (s.default !== undefined) return s.default;
  if (s.enum?.length) return s.enum[0];
  const t = Array.isArray(s.type) ? s.type.find((x) => x !== "null") : s.type;
  switch (t) {
    case "string": return "";
    case "integer":
    case "number": return 0;
    case "boolean": return false;
    case "array": return [];
    case "object": return skeleton(s);
    default: return null;
  }
}

/** A JSON object with one key per property of the tool's input schema, ready to fill in. */
export function skeleton(schema: Record<string, unknown> | null | undefined): Record<string, unknown> {
  const props = (schema as Schema | null | undefined)?.properties ?? {};
  return Object.fromEntries(Object.entries(props).map(([k, v]) => [k, sample(v)]));
}

export const pretty = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v, null, 2));
