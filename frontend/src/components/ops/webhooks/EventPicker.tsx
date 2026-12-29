// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { X } from "lucide-react";
import { useMemo, useState } from "react";
import { Check, Search } from "@/components/admin/ui";
import { Badge, Button, Input } from "@/components/shell";
import type { EventInfo } from "./types";

/** Pick event names and prefixes (`audit.token.*`) grouped by area; any other pattern can be typed in. */
export default function EventPicker({ catalogue, value, onChange }: { catalogue: EventInfo[]; value: string[]; onChange: (v: string[]) => void }) {
  const [q, setQ] = useState("");
  const [custom, setCustom] = useState("");
  const groups = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const out = new Map<string, EventInfo[]>();
    for (const e of catalogue) {
      if (needle && !`${e.name} ${e.label} ${e.group}`.toLowerCase().includes(needle)) continue;
      out.set(e.group, [...(out.get(e.group) ?? []), e]);
    }
    return [...out.entries()];
  }, [catalogue, q]);
  const known = new Set(catalogue.map((e) => e.name));
  const extra = value.filter((v) => !known.has(v));
  const toggle = (name: string, on: boolean) => onChange(on ? [...value, name] : value.filter((v) => v !== name));
  const addCustom = () => {
    const name = custom.trim().toLowerCase();
    if (name && !value.includes(name)) onChange([...value, name]);
    setCustom("");
  };

  return (
    <div className="overflow-hidden rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)]">
      <div className="flex items-center gap-3 border-b border-[var(--divider)] p-2">
        <Search value={q} onChange={setQ} placeholder="Filter events" className="min-w-0 flex-1" />
        <Badge tone={value.length > 0 ? "info" : "neutral"}>{value.length} selected</Badge>
      </div>
      <div className="max-h-64 overflow-auto p-3">
        {groups.length === 0 && <div className="py-3 text-center text-[var(--muted)]">No event matches</div>}
        {groups.map(([group, events]) => (
          <div key={group} className="mb-3 last:mb-0">
            <div className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{group}</div>
            <div className="grid gap-1.5">
              {events.map((e) => (
                <Check key={e.name} checked={value.includes(e.name)} onChange={(on) => toggle(e.name, on)}>
                  <span className="mono">{e.name}</span>
                  <span className="ml-2 text-[12px] text-[var(--muted)]">{e.label}</span>
                </Check>
              ))}
            </div>
          </div>
        ))}
      </div>
      <div className="flex items-center gap-2 border-t border-[var(--divider)] p-2">
        <Input wrapperClassName="min-w-0 flex-1" value={custom} placeholder="Other pattern, for example audit.job.run" aria-label="Other event pattern"
          onChange={(e) => setCustom(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addCustom(); } }} />
        <Button disabled={!custom.trim()} onClick={addCustom}>Add</Button>
      </div>
      {extra.length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-[var(--divider)] p-2">
          {extra.map((p) => (
            <Badge key={p} tone="violet" className="mono gap-1.5 pr-1">
              {p}
              <button type="button" aria-label={`Remove ${p}`} onClick={() => toggle(p, false)} className="flex cursor-pointer rounded hover:text-[var(--text)]"><X /></button>
            </Badge>
          ))}
        </div>
      )}
    </div>
  );
}
