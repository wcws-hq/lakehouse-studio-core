// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, IconButton, Input, Menu, Select, cx, type MenuEntry, type SelectOption } from "@/components/shell";
import { usePolled } from "./hooks";
import type { AppResource, ResourceType } from "./types";

export type DraftResource = { uid: number; key: string; type: string; resource_id: string | null; resource_name: string; permission: string };
type Option = { id: string; name: string };

function source<T>(path: string, map: (d: T) => Option[]) {
  return { path, map: (d: unknown) => map(d as T) };
}

/** Where each resource type gets its choices. Every list comes from an existing Lakehouse Studio endpoint. */
const SOURCES: Record<string, { path: string; map: (d: unknown) => Option[] }> = {
  sql_warehouse: source<{ id: string; name: string }[]>("/api/warehouses", (d) => d.map((w) => ({ id: w.id, name: w.name }))),
  vyx_space: source<{ items: { id: string; name: string }[] }>("/api/vyx/spaces", (d) => d.items.map((s) => ({ id: s.id, name: s.name }))),
  job: source<{ id: number; name: string }[]>("/api/jobs", (d) => d.map((j) => ({ id: String(j.id), name: j.name }))),
  serving_endpoint: source<{ items: { name: string }[] }>("/api/serving", (d) => d.items.map((e) => ({ id: e.name, name: e.name }))),
  model: source<{ items: { name: string }[] }>("/api/models", (d) => d.items.map((m) => ({ id: m.name, name: m.name }))),
  experiment: source<{ items: { experiment_id: string; name: string }[] }>("/api/experiments", (d) => d.items.map((e) => ({ id: e.experiment_id, name: e.name }))),
  uc_table: source<{ name: string }[]>("/api/catalog/tables?schema=main", (d) => d.map((t) => ({ id: `main.${t.name}`, name: `main.${t.name}` }))),
  app: source<{ items: { id: string; name: string }[] }>("/api/apps", (d) => d.items.map((a) => ({ id: a.id, name: a.name }))),
};

const POPULAR = ["sql_warehouse", "vyx_space", "job"];
let nextUid = 1;

export function useResourceTypes() {
  return usePolled<{ items: ResourceType[] }>("/api/apps/resource-types", 3_600_000).data?.items ?? null;
}

function useOptions(type: string) {
  const [state, setState] = useState<{ type: string; options: Option[] | null; error: string | null }>({ type, options: null, error: null });
  useEffect(() => {
    let cancelled = false;
    const src = SOURCES[type];
    api<unknown>(src.path)
      .then((d) => { if (!cancelled) setState({ type, options: src.map(d), error: null }); })
      .catch((e: Error) => { if (!cancelled) setState({ type, options: [], error: e.message }); });
    return () => { cancelled = true; };
  }, [type]);
  return state.type === type ? state : { type, options: null, error: null };
}

const slug = (type: string) => type.replace(/_/g, "-");

/** Name of the environment variable that carries a resource id to the app (mirrors app.apps.resources.env_name). */
export const resourceEnvName = (key: string) => `LAKEHOUSE_RESOURCE_${key.replace(/[^A-Za-z0-9]/g, "_").toUpperCase()}`;

function newDraft(type: string, existing: DraftResource[], key?: string): DraftResource {
  const base = key ?? slug(type);
  let candidate = base;
  for (let n = 2; existing.some((r) => r.key === candidate); n++) candidate = `${base}-${n}`;
  return { uid: nextUid++, key: candidate, type, resource_id: null, resource_name: "", permission: "" };
}

export const fromStored = (items: AppResource[]): DraftResource[] =>
  items.map((r) => ({ uid: nextUid++, key: r.key, type: r.type, resource_id: r.resource_id, resource_name: r.resource_name, permission: r.permission }));

/** Resources that are filled in, in the shape the API takes. Rows with no choice are left out. */
export const toPayload = (rows: DraftResource[]) =>
  rows.filter((r) => r.resource_id).map((r) => ({ key: r.key.trim(), type: r.type, resource_id: r.resource_id as string, resource_name: r.resource_name, permission: r.permission || undefined }));

export function ResourcePicker({ type, label, value, onChange, optional, invalid }:
  { type: string; label: string; value: string | null; onChange: (id: string | null, name: string) => void; optional?: boolean; invalid?: boolean }) {
  const { options, error } = useOptions(type);
  const NONE = "__none__";
  const list: SelectOption[] = [
    ...(optional ? [{ value: NONE, label: <span className="text-[var(--muted)]">None, use the default engine</span> }] : []),
    ...(options ?? []).map((o) => ({ value: o.id, label: o.name })),
  ];
  const placeholder = options === null ? "Loading..." : `Select a ${label}`;
  return (
    <div>
      <Select value={value} options={list} placeholder={placeholder} invalid={invalid} aria-label={label} className="w-full"
        onChange={(v) => (v === NONE ? onChange(null, "") : onChange(v, options?.find((o) => o.id === v)?.name ?? v))} />
      {error && <div className="mt-1 text-[12px] text-[var(--err)]">Could not load the list: {error}</div>}
      {options !== null && options.length === 0 && !error && <div className="mt-1 text-[12px] text-[var(--muted)]">Nothing to choose from yet: no {label} has been created.</div>}
    </div>
  );
}

/** Editable list of resources with the Add resource menu. Used by the create wizard and the Resources tab. */
export function ResourceEditor({ rows, onChange, showInvalid }: { rows: DraftResource[]; onChange: (rows: DraftResource[]) => void; showInvalid?: boolean }) {
  const types = useResourceTypes();
  const labelOf = (t: string) => types?.find((x) => x.type === t)?.label ?? t;
  const patch = (uid: number, p: Partial<DraftResource>) => onChange(rows.map((r) => (r.uid === uid ? { ...r, ...p } : r)));
  const entry = (t: string) => ({ label: labelOf(t), onSelect: () => onChange([...rows, newDraft(t, rows)]) });
  const known = (types ?? []).map((t) => t.type).filter((t) => t in SOURCES);
  const items: MenuEntry[] = [
    { type: "label", label: "Popular" },
    ...POPULAR.filter((t) => known.includes(t)).map(entry),
    { type: "label", label: "Others" },
    ...known.filter((t) => !POPULAR.includes(t)).map(entry),
  ];

  return (
    <div>
      <Menu trigger={<Button icon={<Plus />} disabled={!types}>Add resource</Button>} items={items} />
      {rows.map((r) => {
        const perms = types?.find((t) => t.type === r.type)?.permissions ?? [];
        const permission = r.permission || perms[0] || "";
        const missing = showInvalid && !r.resource_id;
        return (
          <div key={r.uid} className="mt-3 grid grid-cols-[minmax(0,1fr)_130px_150px_32px] items-end gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 max-md:grid-cols-1">
            <div>
              <div className="mb-1 font-medium">{labelOf(r.type)}</div>
              <ResourcePicker type={r.type} label={labelOf(r.type)} value={r.resource_id} invalid={missing}
                onChange={(id, name) => patch(r.uid, { resource_id: id, resource_name: name })} />
            </div>
            <div>
              <div className="mb-1 font-medium">Permission</div>
              <Select value={permission} options={perms.map((p) => ({ value: p, label: p }))} aria-label="Permission" className="w-full" onChange={(v) => patch(r.uid, { permission: v })} />
            </div>
            <div>
              <div className="mb-1 font-medium">Resource key</div>
              <Input value={r.key} aria-label="Resource key" wrapperClassName="w-full" onChange={(e) => patch(r.uid, { key: e.target.value })} />
            </div>
            <IconButton label={`Remove ${r.key}`} icon={<Trash2 />} onClick={() => onChange(rows.filter((x) => x.uid !== r.uid))} className={cx(missing && "text-[var(--err)]")} />
          </div>
        );
      })}
      {rows.length === 0 && types && <p className="mt-3 text-[var(--muted)]">No resources yet. Add one and its id reaches the app as an environment variable.</p>}
    </div>
  );
}
