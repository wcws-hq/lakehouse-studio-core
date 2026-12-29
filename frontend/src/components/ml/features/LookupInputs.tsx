// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Check, ChevronDown } from "lucide-react";
import { Field, Input, Popover, Select, cx } from "@/components/shell";
import { ButtonGroup, SearchBox } from "../ui";
import type { Entity, FService, FView } from "./shared";

export type Store = { entities: Entity[]; views: FView[]; services: FService[] };
export type Source = { mode: "service" | "features"; service: string; refs: string[] };
export type KeyDef = { joinKey: string; valueType: string };

export const emptySource = (store: Store): Source => ({ mode: "features", service: store.services[0]?.name ?? "", refs: [] });

/** Every view:feature reference offered by the multi-select. */
function allRefs(views: FView[]): string[] {
  return views.flatMap((v) => v.features.map((f) => `${v.name}:${f.name}`));
}

export function sourceBody(s: Source): { service: string } | { features: string[] } {
  return s.mode === "service" ? { service: s.service } : { features: s.refs };
}

export function sourceReady(s: Source): boolean {
  return s.mode === "service" ? s.service !== "" : s.refs.length > 0;
}

/** Distinct entity join keys needed by the selected features. */
export function joinKeys(s: Source, store: Store): KeyDef[] {
  const names = s.mode === "service"
    ? (store.services.find((x) => x.name === s.service)?.features.map((f) => f.view) ?? [])
    : s.refs.map((r) => r.split(":")[0]);
  const seen = new Map<string, KeyDef>();
  for (const n of new Set(names)) {
    const ent = store.entities.find((e) => e.name === store.views.find((v) => v.name === n)?.entity);
    if (ent && !seen.has(ent.join_key)) seen.set(ent.join_key, { joinKey: ent.join_key, valueType: ent.value_type });
  }
  return [...seen.values()];
}

/** One entity row per position across the comma separated key values. */
export function buildEntities(keys: KeyDef[], values: Record<string, string>): { rows: Record<string, string>[]; error: string | null } {
  const lists = keys.map((k) => (values[k.joinKey] ?? "").split(",").map((x) => x.trim()).filter(Boolean));
  const missing = keys.find((_, i) => lists[i].length === 0);
  if (missing) return { rows: [], error: `Enter a value for ${missing.joinKey}` };
  const n = Math.max(...lists.map((l) => l.length));
  if (lists.some((l) => l.length !== n && l.length !== 1)) return { rows: [], error: "Give each key the same number of values, or a single value" };
  const rows = Array.from({ length: n }, (_, i) => Object.fromEntries(keys.map((k, j) => [k.joinKey, lists[j][lists[j].length === 1 ? 0 : i]])));
  return { rows, error: null };
}

/** Multi-select of `view:feature` references in a popover with search and checkboxes. */
function FeaturePicker({ refs, value, onChange }: { refs: string[]; value: string[]; onChange: (v: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const anchor = useRef<HTMLButtonElement>(null);
  const shown = refs.filter((r) => r.toLowerCase().includes(q.trim().toLowerCase()));
  return (
    <>
      <button ref={anchor} type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className={cx("inline-flex h-8 min-w-[280px] cursor-pointer items-center gap-2 rounded border bg-[var(--surface-2)] px-3 text-left transition-[border-color,box-shadow]",
          open ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]" : "border-[var(--control-border)] hover:border-[var(--muted)]")}>
        <span className={cx("flex-1 truncate", value.length === 0 && "text-[var(--muted)]")}>{value.length === 0 ? "Select features" : value.length === 1 ? value[0] : `${value.length} features selected`}</span>
        <ChevronDown size={16} className="text-[var(--muted)]" />
      </button>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} matchWidth className="py-1" style={{ minWidth: 320 }} ignore={[anchor]}>
        <div className="px-2 pb-1"><SearchBox value={q} onChange={setQ} placeholder="Search features" className="h-7" /></div>
        <div className="max-h-[280px] overflow-auto">
          {shown.map((r) => {
            const on = value.includes(r);
            return (
              <button key={r} type="button" onClick={() => onChange(on ? value.filter((x) => x !== r) : [...value, r])} className="flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-[var(--hover)]">
                <span className={cx("grid size-4 place-items-center rounded-[4px] border", on ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-fg)]" : "border-[var(--control-border)]")}>{on && <Check size={12} strokeWidth={3} />}</span>
                <span className="truncate">{r}</span>
              </button>
            );
          })}
          {shown.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No matching features</div>}
        </div>
      </Popover>
    </>
  );
}

export function SourcePicker({ source, onChange, store }: { source: Source; onChange: (s: Source) => void; store: Store }) {
  return (
    <div className="space-y-3">
      <div>
        <div className="mb-1 font-semibold">Features from</div>
        <ButtonGroup value={source.mode} onChange={(mode) => onChange({ ...source, mode })}
          options={[{ value: "features", label: "Features" }, { value: "service", label: "Feature service" }]} />
      </div>
      {source.mode === "service" ? (
        store.services.length === 0
          ? <div className="text-[var(--muted)]">No feature services exist. Create one on the Feature services tab.</div>
          : (
            <Select value={source.service} onChange={(service) => onChange({ ...source, service })} className="w-[280px]" aria-label="Feature service"
              options={store.services.map((s) => ({ value: s.name, label: s.name }))} />
          )
      ) : (
        store.views.length === 0
          ? <div className="text-[var(--muted)]">No feature views exist yet.</div>
          : <FeaturePicker refs={allRefs(store.views)} value={source.refs} onChange={(refs) => onChange({ ...source, refs })} />
      )}
    </div>
  );
}

export function KeyInputs({ keys, values, onChange }: { keys: KeyDef[]; values: Record<string, string>; onChange: (v: Record<string, string>) => void }) {
  if (keys.length === 0) return <div className="text-[var(--muted)]">Choose features to enter entity keys.</div>;
  return (
    <div className="grid grid-cols-2 gap-3">
      {keys.map((k) => (
        <Field key={k.joinKey} label={`${k.joinKey} (${k.valueType})`} hint="Several keys can be given as a comma separated list">
          <Input value={values[k.joinKey] ?? ""} placeholder={k.valueType === "INT64" ? "1, 2, 3" : "a, b, c"} wrapperClassName="w-full"
            onChange={(e) => onChange({ ...values, [k.joinKey]: e.target.value })} />
        </Field>
      ))}
    </div>
  );
}
