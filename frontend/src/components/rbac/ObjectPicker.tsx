// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Input, Select } from "@/components/shell";
import { Field } from "@/components/admin/ui";
import { useRegistry } from "./useRbac";

/** Registry kinds the catalog search can find, with the search type and where the object id comes from (the full name for tables, the id after the prefix otherwise). */
const SEARCHABLE: Record<string, { type: string; byFqn?: boolean }> = {
  table: { type: "table", byFqn: true },
  notebook: { type: "notebook" },
  query: { type: "query" },
  dashboard: { type: "dashboard" },
  job: { type: "job" },
  "vyx-space": { type: "vyx" },
};

type Hit = { asset_id: string; name: string; fqn: string };

type Props = {
  kind: string;
  onKind: (k: string) => void;
  object: string;
  onObject: (o: string) => void;
  /** Access level; empty means any. */
  level: string;
  onLevel: (l: string) => void;
  levels: string[];
};

/** Object kind from the registry, an object id with type-ahead search where the catalog can find that kind, and a level. */
export function ObjectPicker({ kind, onKind, object, onObject, level, onLevel, levels }: Props) {
  const registry = useRegistry();
  const spec = SEARCHABLE[kind];
  const [hits, setHits] = useState<{ id: string; name: string }[]>([]);
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    if (!spec || object.trim().length < 2) return;
    let alive = true;
    const t = setTimeout(() => {
      api<{ items: Hit[] }>(`/api/discover/search?${new URLSearchParams({ q: object.trim(), type: spec.type, limit: "8" })}`, { quiet: true })
        .then((r) => { if (alive) setHits(r.items.map((a) => ({ id: spec.byFqn ? a.fqn : a.asset_id.slice(a.asset_id.indexOf(":") + 1), name: a.name }))); })
        .catch(() => { if (alive) setHits([]); });
    }, 180);
    return () => { alive = false; clearTimeout(t); };
  }, [spec, object]);

  const open = focused && !!spec && object.trim().length >= 2 && hits.length > 0 && !hits.some((h) => h.id === object);
  return (
    <>
      <Field label="Kind" className="w-[220px]">
        <Select aria-label="Object kind" value={kind || null} onChange={onKind} placeholder="Select a kind" options={(registry.data?.object_kinds ?? []).map((k) => ({ value: k.kind, label: k.label }))} />
      </Field>
      <Field label="Object id" hint={spec ? "Type a name to search, or paste an id." : "Paste the object id."} className="relative w-[320px]">
        <Input value={object} wrapperClassName="w-full" placeholder={spec ? "Search by name" : "Object id"} onChange={(e) => onObject(e.target.value)}
          onFocus={() => setFocused(true)} onBlur={() => setTimeout(() => setFocused(false), 120)} role="combobox" aria-expanded={open} aria-autocomplete="list" />
        {open && (
          <ul role="listbox" aria-label="Matching objects" className="absolute left-0 right-0 top-full z-20 mt-1 max-h-[220px] overflow-auto rounded-lg border border-[var(--line-strong)] bg-[var(--panel)] p-1 shadow-[var(--shadow-menu)]">
            {hits.map((h) => (
              <li key={h.id} role="option" aria-selected={false} className="cursor-pointer rounded-md px-2.5 py-1.5 hover:bg-[var(--hover)]" onMouseDown={(e) => { e.preventDefault(); onObject(h.id); }}>
                <div>{h.name}</div><div className="mono text-[11px] text-[var(--muted)]">{h.id}</div>
              </li>
            ))}
          </ul>
        )}
      </Field>
      <Field label="Level" className="w-[200px]">
        <Select aria-label="Access level" value={level} onChange={onLevel} disabled={!kind} options={[{ value: "", label: "Any level" }, ...levels.map((l) => ({ value: l, label: l }))]} />
      </Field>
    </>
  );
}
