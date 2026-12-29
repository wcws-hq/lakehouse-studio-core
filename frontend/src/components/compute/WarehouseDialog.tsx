// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ChevronDown, ChevronRight, Plus, X } from "lucide-react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { Button, cx, Dialog, Field, IconButton, Input, Select, toast } from "@/components/shell";
import type { Warehouse, WarehouseMeta } from "./types";
import type { Wh } from "./warehouses/model";

const TYPE_HELP: Record<Warehouse["type"], string> = {
  Serverless: "Resumes automatically when a query arrives and stops when idle.",
  Pro: "Resumes automatically when a query arrives.",
  Classic: "Resumes automatically when a query arrives.",
};

export default function WarehouseDialog({ meta, warehouse, onClose, onSaved }: { meta: WarehouseMeta; warehouse: Wh | null; onClose: () => void; onSaved: (w: Wh) => void }) {
  const [name, setName] = useState(warehouse?.name ?? "");
  const [engine, setEngine] = useState(warehouse?.engine ?? meta.default_engine);
  const [type, setType] = useState<Warehouse["type"]>(warehouse?.type ?? "Serverless");
  const [size, setSize] = useState(warehouse?.size ?? meta.defaults.size);
  const initialStop = warehouse?.auto_stop_minutes ?? meta.defaults.auto_stop_minutes;
  const [autoStopOn, setAutoStopOn] = useState(initialStop > 0);
  const [autoStop, setAutoStop] = useState(String(initialStop > 0 ? initialStop : 10));
  const [minC, setMinC] = useState(String(warehouse?.min_clusters ?? 1));
  const [maxC, setMaxC] = useState(String(warehouse?.max_clusters ?? 1));
  const [tags, setTags] = useState<{ k: string; v: string }[]>(Object.entries(warehouse?.tags ?? {}).map(([k, v]) => ({ k, v })));
  const [advanced, setAdvanced] = useState(tags.length > 0);
  const [start, setStart] = useState(false);
  const [busy, setBusy] = useState(false);
  const engineLocked = warehouse != null && warehouse.state !== "Stopped";
  const dbu = meta.sizes.find((s) => s.name === size)?.dbu;

  const stop = Number(autoStop);
  const min = Number(minC);
  const max = Number(maxC);
  const clusterBad = !Number.isInteger(min) || !Number.isInteger(max) || min < 1 || max < min || max > meta.max_clusters;
  const stopBad = autoStopOn && (!Number.isInteger(stop) || stop < 1 || stop > 10080);
  const keys = tags.filter((t) => t.k.trim()).map((t) => t.k.trim());
  const problem =
    !name.trim() ? "Enter a name." :
    stopBad ? "Auto stop must be a whole number of minutes between 1 and 10080." :
    clusterBad ? `Scaling needs 1 <= min <= max <= ${meta.max_clusters}.` :
    tags.some((t) => !t.k.trim() && t.v.trim()) ? "Tag keys cannot be empty." :
    new Set(keys).size !== keys.length ? "Tag keys must be unique." : null;

  async function save() {
    if (busy || problem) return;
    setBusy(true);
    try {
      const body = {
        name: name.trim(), engine, type, size, auto_stop_minutes: autoStopOn ? stop : 0, min_clusters: min, max_clusters: max,
        tags: Object.fromEntries(tags.filter((t) => t.k.trim()).map((t) => [t.k.trim(), t.v.trim()])), ...(warehouse ? {} : { start }),
      };
      const saved = await api<Wh>(warehouse ? `/api/warehouses/${warehouse.id}` : "/api/warehouses", { method: warehouse ? "PATCH" : "POST", body: JSON.stringify(body) });
      toast.success(warehouse ? "Warehouse saved" : "Warehouse created", { description: saved.name });
      onSaved(saved);
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title={warehouse ? `Edit ${warehouse.name}` : "New SQL warehouse"} onClose={onClose} width={600} dismissOnBackdrop={false}
      footer={<>
        <div role="status" className="mr-auto min-w-0 flex-1 self-center text-[12px] text-[var(--err)]">{problem && (name || warehouse) ? problem : ""}</div>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={problem !== null} onClick={save}>{warehouse ? "Save" : "Create"}</Button>
      </>}>
      <div className="flex flex-col gap-4" onKeyDown={(e) => { if (e.key === "Enter" && (e.target as HTMLElement).tagName === "INPUT" && (e.target as HTMLInputElement).type === "text") void save(); }}>
        <Field label="Name" required>
          <Input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} wrapperClassName="w-full" placeholder="analytics" data-autofocus />
        </Field>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Engine" hint={engineLocked ? "Stop the warehouse to change its engine." : "Queries on this warehouse run on this engine."}>
            <Select aria-label="Engine" className="w-full" value={engine} onChange={setEngine} disabled={engineLocked} options={meta.engines.map((e) => ({ value: e, label: e }))} />
          </Field>
          <Field label="Cluster size" hint={dbu !== undefined ? `${dbu} DBU per cluster. A sizing label; it does not change how the engine executes.` : undefined}>
            <Select aria-label="Cluster size" className="w-full" value={size} onChange={setSize} options={meta.sizes.map((s) => ({ value: s.name, label: s.name, description: `${s.dbu} DBU` }))} />
          </Field>
        </div>
        <div>
          <div className="mb-1 font-medium">Type</div>
          <div className="grid grid-cols-3 gap-2" role="radiogroup" aria-label="Warehouse type">
            {meta.types.map((t) => (
              <label key={t} className={cx("flex cursor-pointer flex-col gap-0.5 rounded-lg border px-3 py-2 transition-[border-color,background-color,box-shadow]",
                type === t ? "border-[var(--accent)] bg-[var(--accent-bg)] shadow-[0_0_0_3px_var(--ring)]" : "border-[var(--control-border)] hover:border-[var(--muted)]")}>
                <span className="flex items-center gap-2 font-semibold">
                  <input type="radio" name="wh-type" className="accent-[var(--accent)]" checked={type === t} onChange={() => setType(t)} />{t}
                </span>
                <span className="text-[12px] leading-4 text-[var(--muted)]">{TYPE_HELP[t]}</span>
              </label>
            ))}
          </div>
        </div>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Auto stop" hint={autoStopOn ? "Stops after it has been idle this long." : "Keeps running until you stop it."}>
            <div className="flex h-8 items-center gap-2">
              <Check checked={autoStopOn} onChange={setAutoStopOn}><span className="sr-only">Turn on auto stop</span></Check>
              <Input aria-label="Auto stop minutes" type="number" min={1} max={10080} wrapperClassName="w-24" disabled={!autoStopOn} invalid={stopBad} value={autoStop} onChange={(e) => setAutoStop(e.target.value)} />
              <span className="text-[var(--muted)]">minutes idle</span>
            </div>
          </Field>
          <Field label="Cluster count" hint={`Each cluster runs up to ${meta.queries_per_cluster} queries at once. Further queries are rejected.`}>
            <div className="flex h-8 items-center gap-2">
              <span className="text-[var(--muted)]">Min</span>
              <Input aria-label="Minimum clusters" type="number" min={1} max={meta.max_clusters} wrapperClassName="w-20" invalid={clusterBad} value={minC} onChange={(e) => setMinC(e.target.value)} />
              <span className="text-[var(--muted)]">Max</span>
              <Input aria-label="Maximum clusters" type="number" min={1} max={meta.max_clusters} wrapperClassName="w-20" invalid={clusterBad} value={maxC} onChange={(e) => setMaxC(e.target.value)} />
            </div>
          </Field>
        </div>
        <div>
          <button type="button" aria-expanded={advanced} onClick={() => setAdvanced((a) => !a)} className="inline-flex cursor-pointer items-center gap-1 rounded font-medium text-[var(--accent-text)] hover:underline">
            {advanced ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}Advanced options
          </button>
          {advanced && (
            <div className="mt-3 flex flex-col gap-2">
              <div className="font-medium">Tags</div>
              {tags.map((t, i) => (
                <div key={i} className="flex items-center gap-2">
                  <Input aria-label={`Tag key ${i + 1}`} placeholder="Key" wrapperClassName="flex-1" value={t.k} onChange={(e) => setTags(tags.map((x, j) => (j === i ? { ...x, k: e.target.value } : x)))} />
                  <Input aria-label={`Tag value ${i + 1}`} placeholder="Value" wrapperClassName="flex-1" value={t.v} onChange={(e) => setTags(tags.map((x, j) => (j === i ? { ...x, v: e.target.value } : x)))} />
                  <IconButton label={`Remove tag ${i + 1}`} icon={<X />} onClick={() => setTags(tags.filter((_, j) => j !== i))} />
                </div>
              ))}
              <Button size="sm" className="w-fit" icon={<Plus />} disabled={tags.length >= 20} onClick={() => setTags([...tags, { k: "", v: "" }])}>Add tag</Button>
              <div className="text-[12px] text-[var(--muted)]">Tags are free-form labels stored with the warehouse.</div>
            </div>
          )}
        </div>
        {!warehouse && <Check checked={start} onChange={setStart}>Start the warehouse after creating it</Check>}
      </div>
    </Dialog>
  );
}
