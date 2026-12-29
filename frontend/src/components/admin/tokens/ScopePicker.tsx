// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId, useMemo, useState } from "react";
import { Badge } from "@/components/shell";
import { Search } from "../ui";
import { RiskBadge } from "./RiskBadge";
import { dropImplied, expandScopes, type ScopeCatalog, type ScopeDef } from "./scopes";

type Props = {
  catalog: ScopeCatalog;
  byId: Map<string, ScopeDef>;
  /** What the user ticked. Scopes these imply show as ticked and locked. */
  selected: string[];
  onChange: (ids: string[]) => void;
  /** Why a scope cannot be ticked, or null when it can. */
  blockedReason: (scope: ScopeDef) => string | null;
};

/** Permissions grouped by area, each with a plain description and its access level. */
export function ScopePicker({ catalog, byId, selected, onChange, blockedReason }: Props) {
  const uid = useId();
  const [query, setQuery] = useState("");

  const impliedBy = useMemo(() => {
    const out = new Map<string, string>();
    for (const id of selected) {
      for (const next of expandScopes(byId.get(id)?.implies ?? [], byId)) if (!out.has(next)) out.set(next, id);
    }
    return out;
  }, [selected, byId]);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const areaLabel = new Map(catalog.areas.map((a) => [a.id, a.label]));
    return catalog.areas
      .map((area) => ({
        area,
        scopes: catalog.scopes.filter((s) => s.area === area.id && (!q || `${s.id} ${s.label} ${s.description} ${areaLabel.get(s.area)}`.toLowerCase().includes(q))),
      }))
      .filter((g) => g.scopes.length > 0);
  }, [catalog, query]);

  function toggle(scope: ScopeDef, on: boolean) {
    if (!on) return onChange(selected.filter((id) => id !== scope.id));
    onChange(dropImplied([...selected, scope.id], byId));
  }

  return (
    <div className="rounded-[4px] border border-[var(--border)]">
      <div className="border-b p-2" style={{ borderColor: "var(--border-soft, var(--border))" }}>
        <Search value={query} onChange={setQuery} placeholder="Filter permissions" />
      </div>
      <div className="max-h-[340px] overflow-auto p-2">
        {groups.length === 0 && <div className="py-6 text-center text-[13px] text-[var(--muted)]">No permissions match your filter.</div>}
        {groups.map(({ area, scopes }) => {
          const ticked = scopes.filter((s) => selected.includes(s.id) || impliedBy.has(s.id)).length;
          return (
            <fieldset key={area.id} className="mb-3 last:mb-0">
              <legend className="flex w-full items-baseline gap-2 py-1 text-[13px] font-semibold">
                {area.label}
                <span className="text-xs font-normal text-[var(--muted)]">{ticked} of {scopes.length} ticked</span>
              </legend>
              <p className="mb-1 text-xs text-[var(--muted)]">{area.description}</p>
              <ul className="space-y-1">
                {scopes.map((scope) => {
                  const implier = impliedBy.get(scope.id);
                  const blocked = blockedReason(scope);
                  const locked = implier !== undefined && !selected.includes(scope.id);
                  const checked = selected.includes(scope.id) || implier !== undefined;
                  const disabled = locked || (blocked !== null && !checked);
                  const note = locked && implier ? `Included with "${byId.get(implier)?.label ?? implier}".` : blocked;
                  const base = `${uid}-${scope.id}`;
                  return (
                    <li key={scope.id} className={`flex items-start gap-2 rounded-[4px] px-2 py-1.5 ${disabled ? "opacity-60" : "hover:bg-[var(--nav-active)]"}`}>
                      <input id={base} type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--accent)]" checked={checked} disabled={disabled}
                        aria-labelledby={`${base}-label`} aria-describedby={`${base}-desc`} onChange={(e) => toggle(scope, e.target.checked)} />
                      <div className="min-w-0 flex-1 text-[13px]">
                        <div className="flex flex-wrap items-center gap-2">
                          <label id={`${base}-label`} htmlFor={base} className="font-medium">{scope.label}</label>
                          <RiskBadge level={scope.level} />
                          {scope.executes_code && <Badge tone="warn">Runs code</Badge>}
                          {scope.restricted && <Badge tone="neutral">Restricted</Badge>}
                        </div>
                        <div id={`${base}-desc`} className="text-xs text-[var(--muted)]">
                          {scope.description}
                          {note && <span className="block text-[var(--text)]">{note}</span>}
                        </div>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </fieldset>
          );
        })}
      </div>
    </div>
  );
}
