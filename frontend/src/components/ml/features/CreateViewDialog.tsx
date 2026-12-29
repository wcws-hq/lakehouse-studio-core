// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Plus, X } from "lucide-react";
import { Button, Dialog, Field, IconButton, Input, Select, toast } from "@/components/shell";
import { TablePicker, useFetch, type SourceTable, type TableChoice } from "../ui";
import { CreateEntityDialog } from "./Entities";
import { ErrText, FEATURE_NAME_RE, NAME_RULE_HINT, type Entity, type FView } from "./shared";

const NO_TS = "";

export function CreateViewDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (v: FView) => void }) {
  const entities = useFetch<{ items: Entity[] }>("/api/features/entities");
  const [name, setName] = useState("");
  const [entityName, setEntityName] = useState("");
  const [source, setSource] = useState<TableChoice>({ engine: "duckdb", schema: "", table: "" });
  const [table, setTable] = useState<SourceTable | null>(null);
  const [keyCol, setKeyCol] = useState("");
  const [tsCol, setTsCol] = useState(NO_TS);
  const [features, setFeatures] = useState<string[]>([]);
  const [ttl, setTtl] = useState("");
  const [online, setOnline] = useState(true);
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState<{ k: string; v: string }[]>([]);
  const [newEntity, setNewEntity] = useState(false);
  const [busy, setBusy] = useState(false);

  const items = entities.data?.items ?? [];
  const entity = items.find((e) => e.name === entityName) ?? items[0] ?? null;
  const cols = table?.columns ?? [];
  const tsOptions = cols.filter((c) => c.kind === "timestamp" || c.kind === "date");
  const eligible = cols.filter((c) => c.name !== keyCol && c.name !== tsCol);
  const chosen = features.filter((f) => eligible.some((c) => c.name === f));

  function applyTable(t: SourceTable | null, ent: Entity | null) {
    setTable(t);
    const key = t?.columns.find((c) => c.name === ent?.join_key)?.name ?? t?.columns[0]?.name ?? "";
    const ts = t?.columns.find((c) => c.kind === "timestamp" || c.kind === "date")?.name ?? NO_TS;
    setKeyCol(key); setTsCol(ts);
    setFeatures((t?.columns ?? []).filter((c) => c.name !== key && c.name !== ts).map((c) => c.name));
  }
  function pickEntity(n: string) {
    setEntityName(n);
    applyTable(table, items.find((e) => e.name === n) ?? null);
  }
  function setKey(k: string) {
    setKeyCol(k);
    setFeatures(cols.filter((c) => c.name !== k && c.name !== tsCol).map((c) => c.name));
  }
  function setTs(t: string) {
    setTsCol(t);
    setFeatures(cols.filter((c) => c.name !== keyCol && c.name !== t).map((c) => c.name));
  }

  async function submit() {
    setBusy(true);
    try {
      const body = {
        name: name.trim(), entity: entity?.name, engine: source.engine, schema_name: source.schema, table: source.table,
        key_column: keyCol, feature_columns: chosen, timestamp_column: tsCol || null,
        ttl_days: ttl.trim() ? Number(ttl) : null, online, description: description || null,
        tags: Object.fromEntries(tags.filter((t) => t.k.trim()).map((t) => [t.k.trim(), t.v])),
      };
      const created = await api<FView>("/api/features/views", { method: "POST", body: JSON.stringify(body) });
      toast.success("Feature view created");
      onCreated(created);
    } catch (err) { toast.error(err); setBusy(false); }
  }

  const ttlBad = ttl.trim() !== "" && !(Number(ttl) >= 0);
  const nameBad = name !== "" && !FEATURE_NAME_RE.test(name.trim());
  const ready = !busy && name.trim() && !nameBad && entity && table && keyCol && chosen.length > 0 && !ttlBad;

  return (
    <>
    <Dialog title="Create feature view" width={760} onClose={() => { if (!busy) onClose(); }}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!ready}>{busy ? "Exporting and applying, 5 to 15 seconds" : "Create"}</Button>
      </>}>
      <div className="space-y-4 pb-2">
        {entities.error && <ErrText message={entities.error} />}
        {entities.data && items.length === 0 && (
          <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] p-3">
            <div className="mb-2 text-[var(--muted)]">A feature view belongs to an entity, which defines the join key. There are no entities yet.</div>
            <Button variant="primary" icon={<Plus />} onClick={() => setNewEntity(true)}>Create an entity</Button>
          </div>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Name" hint={NAME_RULE_HINT} error={nameBad ? NAME_RULE_HINT : undefined}>
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="customer_order_stats" autoFocus maxLength={63} invalid={nameBad} wrapperClassName="w-full" />
          </Field>
          <Field label="Entity" hint={entity ? `Join key ${entity.join_key} (${entity.value_type})` : undefined}>
            <div className="flex gap-2">
              <Select className="min-w-0 flex-1" value={entity?.name ?? ""} onChange={pickEntity} options={items.map((e) => ({ value: e.name, label: e.name }))} />
              <IconButton icon={<Plus />} label="Create entity" onClick={() => setNewEntity(true)} />
            </div>
          </Field>
        </div>
        <div>
          <div className="mb-1 font-semibold">Source table</div>
          <TablePicker value={source} onChange={setSource} onTable={(t) => applyTable(t, entity)} />
        </div>
        {table && (
          <>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Key column" hint={entity && keyCol !== entity.join_key ? `Entity join key is ${entity.join_key}` : undefined}>
                <Select className="w-full" value={keyCol} onChange={setKey} options={cols.map((c) => ({ value: c.name, label: `${c.name} (${c.type})` }))} />
              </Field>
              <Field label="Timestamp column">
                <Select className="w-full" value={tsCol} onChange={setTs}
                  options={[{ value: NO_TS, label: "None, use export time" }, ...tsOptions.map((c) => ({ value: c.name, label: `${c.name} (${c.type})` }))]} />
              </Field>
            </div>
            <div>
              <div className="mb-1 flex items-center gap-3">
                <span className="font-semibold">Feature columns</span>
                <Button variant="link" onClick={() => setFeatures(eligible.map((c) => c.name))}>Select all</Button>
                <Button variant="link" onClick={() => setFeatures([])}>Select none</Button>
              </div>
              <div className="grid max-h-44 grid-cols-2 gap-x-4 gap-y-1 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-2">
                {eligible.map((c) => (
                  <label key={c.name} className="flex min-w-0 cursor-pointer items-center gap-2">
                    <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={chosen.includes(c.name)}
                      onChange={(e) => setFeatures(e.target.checked ? [...chosen, c.name] : chosen.filter((f) => f !== c.name))} />
                    <span className="truncate">{c.name}</span><span className="text-xs text-[var(--muted)]">{c.type}</span>
                  </label>
                ))}
              </div>
            </div>
          </>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label="TTL (days)" hint="Optional. Empty means features never expire">
            <Input type="number" min={0} step="any" value={ttl} onChange={(e) => setTtl(e.target.value)} invalid={ttlBad} wrapperClassName="w-full" />
          </Field>
          <label className="mt-6 flex cursor-pointer items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={online} onChange={(e) => setOnline(e.target.checked)} />Serve online (materialize to the online store)</label>
        </div>
        <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" /></Field>
        <div>
          <div className="mb-1 flex items-center gap-3">
            <span className="font-semibold">Tags</span>
            <Button variant="link" disabled={tags.length >= 20} onClick={() => setTags([...tags, { k: "", v: "" }])}>Add tag</Button>
          </div>
          {tags.map((t, i) => (
            <div key={i} className="mb-2 flex gap-2">
              <Input placeholder="key" value={t.k} onChange={(e) => setTags(tags.map((x, j) => j === i ? { ...x, k: e.target.value } : x))} wrapperClassName="flex-1" />
              <Input placeholder="value" value={t.v} onChange={(e) => setTags(tags.map((x, j) => j === i ? { ...x, v: e.target.value } : x))} wrapperClassName="flex-1" />
              <IconButton icon={<X />} label="Remove tag" onClick={() => setTags(tags.filter((_, j) => j !== i))} />
            </div>
          ))}
        </div>
      </div>
    </Dialog>
      {newEntity && <CreateEntityDialog onClose={() => setNewEntity(false)} onCreated={(e) => { setNewEntity(false); entities.reload(); setEntityName(e.name); applyTable(table, e); }} />}
    </>
  );
}
