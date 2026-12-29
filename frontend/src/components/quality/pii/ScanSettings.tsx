// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Play, Save } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Button, Chip, Field, Input, Select, toast } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { send } from "../shared";
import type { Config, Options } from "./types";

const ZONES = ["UTC", "America/New_York", "America/Chicago", "America/Los_Angeles", "Europe/London", "Europe/Berlin", "Asia/Kolkata", "Asia/Tokyo", "Australia/Sydney"];

type Form = { entities: string[]; threshold: string; sample_size: string; ratio: string; max_columns: string; cron: string; timezone: string; enabled: boolean };

function initial(opts: Options, c: Config | null): Form {
  const d = opts.defaults;
  return {
    entities: c?.entities ?? d.entities, threshold: String(c?.threshold ?? d.threshold), sample_size: String(c?.sample_size ?? d.sample_size), ratio: String(c?.ratio ?? d.ratio),
    max_columns: String(c?.max_columns ?? d.max_columns), cron: c?.cron ?? "", timezone: c?.timezone ?? "UTC", enabled: c?.enabled ?? true,
  };
}

/** What is wrong with a numeric field, or undefined when it holds a number in range (the server would clamp anything else without a word). */
function rangeError(text: string, lo: number, hi: number, whole: boolean): string | undefined {
  const n = Number(text);
  if (text.trim() === "" || !Number.isFinite(n)) return "Enter a number.";
  if (whole && !Number.isInteger(n)) return "Use a whole number.";
  return n < lo || n > hi ? `Use ${lo} to ${hi}.` : undefined;
}

/** Scan configuration of one table: entity types, thresholds, sample size, and the schedule of automatic rescans. Mount with a key per table. */
export default function ScanSettings({ table, opts, config, busy, onScan, onSaved }:
  { table: string; opts: Options; config: Config | null; busy: boolean; onScan: () => void; onSaved: () => void }) {
  const [f, setF] = useState<Form>(() => initial(opts, config));
  const [saving, setSaving] = useState(false);
  const [starting, setStarting] = useState(false);
  const canWrite = useHasPermission("catalog.write"); // saving the settings and scanning need it; the server answers 403 otherwise
  const set = (patch: Partial<Form>) => setF((cur) => ({ ...cur, ...patch }));
  const toggle = (id: string) => set({ entities: f.entities.includes(id) ? f.entities.filter((e) => e !== id) : [...f.entities, id] });
  const body = () => ({
    table, entities: f.entities, threshold: Number(f.threshold), sample_size: Number(f.sample_size), ratio: Number(f.ratio), max_columns: Number(f.max_columns),
  });
  const errors = {
    threshold: rangeError(f.threshold, 0.1, 1, false), sample_size: rangeError(f.sample_size, 1, opts.limits.max_sample_size, true),
    ratio: rangeError(f.ratio, 0.01, 1, false), max_columns: rangeError(f.max_columns, 1, opts.limits.max_columns, true),
  };
  const valid = f.entities.length > 0 && Object.values(errors).every((e) => !e);

  async function scan() {
    // Scan now uses the form values; an unsaved form is scanned as typed, the stored settings stay as they are.
    setStarting(true);
    try { await send("POST", "/api/pii/scan", body()); onScan(); } catch { /* api() already showed the error */ } finally { setStarting(false); }
  }
  async function save() {
    setSaving(true);
    try {
      await send("PUT", "/api/pii/config", { ...body(), cron: f.cron.trim() || null, timezone: f.timezone, enabled: f.enabled });
      toast.success(f.cron.trim() ? "Settings and schedule saved" : "Settings saved");
      onSaved();
    } catch { /* api() already showed the error */ } finally { setSaving(false); }
  }

  return (
    <div className="flex flex-col gap-4">
      <div>
        <div className="mb-1.5 font-medium">Entity types to look for</div>
        <div className="flex flex-wrap gap-1.5">
          {opts.entities.map((e) => <Chip key={e.id} selected={f.entities.includes(e.id)} onClick={() => toggle(e.id)}>{e.label}</Chip>)}
        </div>
        <div className="mt-1 text-[12px] text-[var(--muted)]">Names, places and nationalities come from a language model and produce false positives; the others use patterns and checksums.</div>
      </div>
      <div className="flex flex-wrap gap-3">
        <Field label="Score threshold" hint="0.1 to 1. Phone numbers score 0.4 unless the column name says phone." error={errors.threshold} className="w-[200px]">
          <Input type="number" step="0.05" min={0.1} max={1} value={f.threshold} onChange={(e) => set({ threshold: e.target.value })} wrapperClassName="w-full" />
        </Field>
        <Field label="Sample rows" hint={`Up to ${opts.limits.max_sample_size}.`} error={errors.sample_size} className="w-[140px]">
          <Input type="number" min={1} max={opts.limits.max_sample_size} value={f.sample_size} onChange={(e) => set({ sample_size: e.target.value })} wrapperClassName="w-full" />
        </Field>
        <Field label="Classify at" hint="Share of values with a hit." error={errors.ratio} className="w-[140px]">
          <Input type="number" step="0.05" min={0.01} max={1} value={f.ratio} onChange={(e) => set({ ratio: e.target.value })} wrapperClassName="w-full" />
        </Field>
        <Field label="Max columns" hint={`Text columns only, up to ${opts.limits.max_columns}.`} error={errors.max_columns} className="w-[140px]">
          <Input type="number" min={1} max={opts.limits.max_columns} value={f.max_columns} onChange={(e) => set({ max_columns: e.target.value })} wrapperClassName="w-full" />
        </Field>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Rescan schedule (cron)" hint="Five fields, for example 0 3 * * 1. Empty means no automatic rescan." className="w-[260px]">
          <Input value={f.cron} onChange={(e) => set({ cron: e.target.value })} placeholder="0 3 * * 1" wrapperClassName="w-full" />
        </Field>
        <Field label="Time zone" className="w-[220px]">
          <Select value={f.timezone} onChange={(timezone) => set({ timezone })} options={(ZONES.includes(f.timezone) ? ZONES : [f.timezone, ...ZONES]).map((z) => ({ value: z, label: z }))} aria-label="Time zone" className="w-full" />
        </Field>
        <div className="flex h-8 items-center"><Check checked={f.enabled} onChange={(enabled) => set({ enabled })}>Schedule enabled</Check></div>
        <div className="ml-auto flex gap-2">
          <Button icon={<Save />} loading={saving} disabled={!valid || !canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => void save()}>Save settings</Button>
          <Button variant="primary" icon={<Play />} disabled={!valid || busy || starting || !canWrite} title={canWrite ? undefined : READ_ONLY_REASON} loading={busy || starting} onClick={() => void scan()}>Scan now</Button>
        </div>
      </div>
      {config?.cron && config.enabled && config.next_run_at && (
        <div className="text-[12px] text-[var(--muted)]">Next automatic rescan: {new Date(config.next_run_at).toLocaleString()} ({config.timezone}). Rescans run as the table owner and notify you at most once a day when a new sensitive column has no tag yet.</div>
      )}
    </div>
  );
}
