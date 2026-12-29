// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Building2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge, SearchInput, Skeleton } from "@/components/shell";
import { Check, ErrorBanner } from "@/components/admin/ui";
import { RiskBadge } from "./RiskBadge";
import { useRegistry } from "./useRbac";

type Props = {
  value: Iterable<string>;
  onChange?: (permissions: string[]) => void;
  readOnly?: boolean;
};

/** Permissions grouped by area, with a search box, a plain description, a risk badge and a flag on account-wide permissions. */
export function PermissionMatrix({ value, onChange, readOnly }: Props) {
  const registry = useRegistry();
  const [q, setQ] = useState("");
  const selected = useMemo(() => new Set(value), [value]);
  const editable = !readOnly && !!onChange;

  const groups = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (registry.data?.areas ?? []).map((area) => ({
      area,
      perms: (registry.data?.permissions ?? []).filter((p) => p.area === area.id && (!needle || `${p.key} ${p.label} ${p.description} ${area.label}`.toLowerCase().includes(needle))),
    })).filter((g) => g.perms.length > 0);
  }, [registry.data, q]);

  if (registry.error) return <ErrorBanner onRetry={registry.reload}>{registry.error}</ErrorBanner>;
  if (!registry.data) return <div role="status" aria-label="Loading permissions" className="space-y-2">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-10 w-full" />)}</div>;

  const set = (keys: string[], on: boolean) => {
    const next = new Set(selected);
    for (const k of keys) { if (on) next.add(k); else next.delete(k); }
    onChange?.([...next]);
  };

  return (
    <div>
      <div className="mb-3 flex items-center gap-3">
        <SearchInput value={q} onValueChange={setQ} placeholder="Search permissions" aria-label="Search permissions" wrapperClassName="w-[320px]" />
        <span className="tnum text-[var(--muted)]">{selected.size} of {registry.data.permissions.length} selected</span>
      </div>
      {groups.length === 0 && <div className="rounded-lg border border-[var(--line)] py-8 text-center text-[var(--muted)]">No permission matches your search.</div>}
      <div className="space-y-3">
        {groups.map(({ area, perms }) => {
          const keys = perms.map((p) => p.key);
          const all = keys.every((k) => selected.has(k));
          return (
            <section key={area.id} aria-labelledby={`area-${area.id}`} className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
              <header className="flex items-center gap-3 border-b border-[var(--divider)] px-3 py-2">
                <div className="min-w-0 flex-1">
                  <h4 id={`area-${area.id}`} className="font-semibold">{area.label}</h4>
                  <p className="truncate text-[12px] text-[var(--muted)]">{area.description}</p>
                </div>
                {editable && <Check checked={all} onChange={(v) => set(keys, v)}><span className="text-[12px]">Select all<span className="sr-only"> in {area.label}</span></span></Check>}
              </header>
              <ul>
                {perms.map((p) => (
                  <li key={p.key} className="flex items-start gap-3 border-b border-[var(--divider)] px-3 py-2 last:border-b-0 hover:bg-[var(--zebra)]">
                    <div className="mt-0.5">
                      <Check checked={selected.has(p.key)} disabled={!editable} onChange={(v) => set([p.key], v)}><span className="sr-only">{p.label}</span></Check>
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{p.label}</span>
                        <span className="mono text-[12px] text-[var(--muted)]">{p.key}</span>
                        {p.account && <Badge tone="violet" icon={<Building2 aria-hidden />}>Account-wide</Badge>}
                      </div>
                      <p className="text-[12px] text-[var(--muted)]">{p.description}</p>
                    </div>
                    <RiskBadge risk={p.risk} short />
                  </li>
                ))}
              </ul>
            </section>
          );
        })}
      </div>
    </div>
  );
}
