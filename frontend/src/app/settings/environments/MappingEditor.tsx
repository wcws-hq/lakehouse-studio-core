// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowRight, Plus, Trash2 } from "lucide-react";
import { Button, IconButton, Input } from "@/components/shell";
import type { Mapping } from "@/components/env/types";

type Pair = { from: string; to: string };
export type MappingDraft = { engine: Pair[]; warehouse: Pair[]; catalog: Pair[]; schema: Pair[]; text: Pair[] };
export const EMPTY_MAPPING: MappingDraft = { engine: [], warehouse: [], catalog: [], schema: [], text: [] };

type Group = keyof MappingDraft;
const GROUPS: { id: Group; title: string; from: string; to: string }[] = [
  { id: "engine", title: "Engines", from: "Source engine", to: "Target engine" },
  { id: "warehouse", title: "Warehouses", from: "Source warehouse", to: "Target warehouse" },
  { id: "catalog", title: "Catalogs", from: "Source catalog", to: "Target catalog" },
  { id: "schema", title: "Schemas", from: "Source schema", to: "Target schema" },
  { id: "text", title: "Text find and replace", from: "Find", to: "Replace with" },
];

const filled = (pairs: Pair[]) => pairs.filter((p) => p.from !== "");

/** Draft rows to the API shape; rows without a source value are dropped, and an all-empty mapping becomes undefined. */
export function toMapping(d: MappingDraft): Mapping | undefined {
  const record = (pairs: Pair[]) => Object.fromEntries(filled(pairs).map((p) => [p.from, p.to]));
  const m: Mapping = {};
  if (filled(d.engine).length) m.engine = record(d.engine);
  if (filled(d.warehouse).length) m.warehouse = record(d.warehouse);
  if (filled(d.catalog).length) m.catalog = record(d.catalog);
  if (filled(d.schema).length) m.schema = record(d.schema);
  if (filled(d.text).length) m.text = filled(d.text).map((p) => ({ find: p.from, replace: p.to }));
  return Object.keys(m).length ? m : undefined;
}

export function mappingCount(d: MappingDraft): number {
  return GROUPS.reduce((n, g) => n + filled(d[g.id]).length, 0);
}

function PairRows({ group, pairs, onChange }: { group: (typeof GROUPS)[number]; pairs: Pair[]; onChange: (p: Pair[]) => void }) {
  const set = (i: number, patch: Partial<Pair>) => onChange(pairs.map((p, k) => (k === i ? { ...p, ...patch } : p)));
  return (
    <div>
      <div className="mb-1.5 flex items-center gap-2">
        <span className="text-[13px] font-semibold">{group.title}</span>
        <Button size="sm" icon={<Plus />} onClick={() => onChange([...pairs, { from: "", to: "" }])}>Add</Button>
      </div>
      {pairs.map((p, i) => (
        <div key={i} className="mb-1.5 flex items-center gap-2">
          <Input aria-label={group.from} wrapperClassName="min-w-0 flex-1" className="mono" placeholder={group.from} value={p.from} onChange={(e) => set(i, { from: e.target.value })} />
          <ArrowRight size={14} aria-hidden className="shrink-0 text-[var(--muted)]" />
          <Input aria-label={group.to} wrapperClassName="min-w-0 flex-1" className="mono" placeholder={group.to} value={p.to} onChange={(e) => set(i, { to: e.target.value })} />
          <IconButton label={`Remove ${group.title.toLowerCase()} row`} icon={<Trash2 />} className="hover:text-[var(--err)]" onClick={() => onChange(pairs.filter((_, k) => k !== i))} />
        </div>
      ))}
    </div>
  );
}

/** Rewrites references while promoting: engine, warehouse, catalog and schema names, plus plain text replacements. */
export function MappingEditor({ value, onChange }: { value: MappingDraft; onChange: (d: MappingDraft) => void }) {
  return (
    <div className="space-y-5">
      {GROUPS.map((g) => <PairRows key={g.id} group={g} pairs={value[g.id]} onChange={(p) => onChange({ ...value, [g.id]: p })} />)}
    </div>
  );
}
