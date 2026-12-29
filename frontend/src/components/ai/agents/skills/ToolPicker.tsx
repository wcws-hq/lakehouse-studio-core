// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { SearchInput, Spinner } from "@/components/shell";
import { Check } from "@/components/ai/gateway/ui";
import type { Catalog } from "./types";

type Item = { id: string; label: string; sub?: string };
type Group = { title: string; items: Item[] };

function groupsFrom(catalog: Catalog, selected: string[]): Group[] {
  const groups: Group[] = [
    { title: "SQL", items: [{ id: "sql", label: "sql", sub: "Run read-only SQL queries" }] },
    { title: "MCP tools", items: catalog.mcp.flatMap((s) => s.tools.map((t) => ({ id: `mcp:${s.server_id}:${t.name}`, label: t.name, sub: `${s.server}${s.enabled ? "" : " (disabled)"}${t.description ? `: ${t.description}` : ""}` }))) },
    { title: "AI Search indexes", items: catalog.vector.map((v) => ({ id: `vector:${v.name}`, label: v.name, sub: v.description || `${v.row_count.toLocaleString()} rows, ${v.status}` })) },
    { title: "Vyx spaces", items: catalog.vyx.map((g) => ({ id: `vyx:${g.id}`, label: g.name, sub: g.description })) },
  ];
  const known = new Set(groups.flatMap((g) => g.items.map((i) => i.id)));
  const missing = selected.filter((s) => !known.has(s));
  if (missing.length) groups.push({ title: "No longer available", items: missing.map((id) => ({ id, label: id })) });
  return groups.filter((g) => g.items.length > 0);
}

/** Multi-select over everything a skill may call: SQL, MCP tools, AI Search indexes and Vyx spaces. */
export default function ToolPicker({ catalog, loading, error, value, onChange }: { catalog: Catalog | null; loading: boolean; error: string | null; value: string[]; onChange: (v: string[]) => void }) {
  const [q, setQ] = useState("");
  const groups = useMemo(() => (catalog ? groupsFrom(catalog, value) : []), [catalog, value]);
  const needle = q.trim().toLowerCase();
  const visible = groups
    .map((g) => ({ title: g.title, shown: g.items.filter((i) => !needle || `${i.label} ${i.sub ?? ""}`.toLowerCase().includes(needle)) }))
    .filter((g) => g.shown.length > 0);

  const toggle = (id: string, on: boolean) => onChange(on ? [...value, id] : value.filter((v) => v !== id));
  const toggleGroup = (ids: string[], on: boolean) => onChange(on ? [...value, ...ids.filter((i) => !value.includes(i))] : value.filter((v) => !ids.includes(v)));

  return (
    <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)]">
      <div className="flex items-center gap-3 border-b border-[var(--divider)] p-2">
        <SearchInput value={q} onValueChange={setQ} placeholder="Filter tools" wrapperClassName="w-full" />
        <span className="shrink-0 whitespace-nowrap text-[12px] text-[var(--muted)]">{value.length} selected</span>
      </div>
      <div className="max-h-72 overflow-auto p-2">
        {loading && <div className="flex justify-center py-4"><Spinner size={16} /></div>}
        {error && <div className="py-3 text-center text-[var(--err)]">{error}</div>}
        {catalog && visible.length === 0 && <div className="py-3 text-center text-[var(--muted)]">Nothing matches</div>}
        {visible.map(({ title, shown }) => {
          const ids = shown.map((i) => i.id);
          const all = ids.every((i) => value.includes(i));
          return (
            <div key={title} className="mb-2 last:mb-0">
              <div className="mb-1 flex items-center gap-2 text-[12px] font-semibold text-[var(--muted)]">
                <Check checked={all} onChange={(on) => toggleGroup(ids, on)}>{title}</Check>
              </div>
              <div className="space-y-1 pl-6">
                {shown.map((i) => (
                  <div key={i.id} className="min-w-0">
                    <Check checked={value.includes(i.id)} onChange={(on) => toggle(i.id, on)}>
                      <span className="mono text-[12px]">{i.label}</span>
                      {i.sub && <span className="max-w-[320px] truncate text-[12px] text-[var(--muted)]" title={i.sub}>{i.sub}</span>}
                    </Check>
                  </div>
                ))}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
