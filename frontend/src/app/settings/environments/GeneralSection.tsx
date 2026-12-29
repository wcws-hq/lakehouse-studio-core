// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Database, Tag, Timer } from "lucide-react";
import { Check, Toggle } from "@/components/admin/ui";
import { Field, Input, TextArea } from "@/components/shell";
import { ColorPicker } from "@/components/env/ColorPicker";
import type { Env, EnvColor } from "@/components/env/types";
import { Panel } from "./Panel";
import { patchEnv, type EnvPatch } from "./patchEnv";
import { SaveBar } from "./SaveBar";
import { useSave } from "./useSave";

type Draft = {
  name: string; description: string; color: EnvColor; dbt_target: string; dbt_schema_suffix: string; default_engine: string; default_warehouse: string;
  run_schedulers: boolean; idle_stop_minutes: string; is_default: boolean;
};

function toDraft(e: Env): Draft {
  return {
    name: e.name, description: e.description, color: e.color, dbt_target: e.dbt_target, dbt_schema_suffix: e.dbt_schema_suffix,
    default_engine: e.default_engine ?? "", default_warehouse: e.default_warehouse ?? "", run_schedulers: e.run_schedulers,
    idle_stop_minutes: String(e.idle_stop_minutes), is_default: e.is_default,
  };
}

function toPatch(d: Draft): EnvPatch {
  return {
    name: d.name.trim(), description: d.description, color: d.color, dbt_target: d.dbt_target.trim(), dbt_schema_suffix: d.dbt_schema_suffix.trim(),
    default_engine: d.default_engine.trim() || null, default_warehouse: d.default_warehouse.trim() || null, run_schedulers: d.run_schedulers,
    idle_stop_minutes: Number(d.idle_stop_minutes), is_default: d.is_default,
  };
}

export function GeneralSection({ env, onSaved }: { env: Env; onSaved: () => Promise<void> }) {
  const [draft, setDraft] = useState<Draft>(() => toDraft(env));
  const save = useSave();
  const base = toDraft(env);
  const dirty = JSON.stringify(draft) !== JSON.stringify(base);
  const idle = Number(draft.idle_stop_minutes);
  const valid = draft.name.trim() !== "" && Number.isInteger(idle) && idle >= 0;
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setDraft((d) => ({ ...d, [k]: v }));

  return (
    <div className="max-w-[760px] space-y-4">
      <Panel title="Identity" description="How this environment is named and recognised in the top bar." icon={<Tag />} hue="blue">
        <div className="flex flex-col gap-4">
          <Field label="Name"><Input aria-label="Name" maxLength={60} value={draft.name} onChange={(e) => set("name", e.target.value)} invalid={draft.name.trim() === ""} /></Field>
          <Field label="Description"><TextArea aria-label="Description" rows={2} value={draft.description} onChange={(e) => set("description", e.target.value)} /></Field>
          <div className="flex flex-col gap-1.5">
            <span className="font-medium">Color</span>
            <ColorPicker value={draft.color} onChange={(c) => set("color", c)} />
          </div>
        </div>
      </Panel>
      <Panel title="Defaults" description="What runs use when a request does not choose for itself." icon={<Database />} hue="cyan">
        <div className="grid grid-cols-2 gap-4">
          <Field label="dbt target" hint="The dbt profile target used for runs in this environment."><Input aria-label="dbt target" value={draft.dbt_target} onChange={(e) => set("dbt_target", e.target.value)} /></Field>
          <Field label="Schema suffix" hint="Appended to schema names built by dbt."><Input aria-label="Schema suffix" value={draft.dbt_schema_suffix} onChange={(e) => set("dbt_schema_suffix", e.target.value)} /></Field>
          <Field label="Default engine"><Input aria-label="Default engine" value={draft.default_engine} placeholder="None" onChange={(e) => set("default_engine", e.target.value)} /></Field>
          <Field label="Default warehouse"><Input aria-label="Default warehouse" value={draft.default_warehouse} placeholder="None" onChange={(e) => set("default_warehouse", e.target.value)} /></Field>
        </div>
      </Panel>
      <Panel title="Running" description="When the environment is started and stopped." icon={<Timer />} hue="emerald">
        <div className="flex flex-col gap-4">
          <div className="flex items-center justify-between gap-6">
            <div>
              <div className="text-[13px] font-semibold">Run schedulers continuously</div>
              <div className="text-[13px] text-[var(--muted)]">Off: the environment starts on first use and stops when idle.</div>
            </div>
            <Toggle label="Run schedulers continuously" checked={draft.run_schedulers} onChange={(v) => set("run_schedulers", v)} />
          </div>
          {!draft.run_schedulers && (
            <Field label="Stop after idle minutes" hint="0 keeps the environment running once started.">
              <Input aria-label="Stop after idle minutes" type="number" min={0} wrapperClassName="w-32" value={draft.idle_stop_minutes} onChange={(e) => set("idle_stop_minutes", e.target.value)} invalid={!Number.isInteger(idle) || idle < 0} />
            </Field>
          )}
          <Check checked={draft.is_default} onChange={(v) => set("is_default", v)}>Use as the default environment (for browsers that have not chosen one)</Check>
        </div>
      </Panel>
      <SaveBar dirty={dirty} valid={valid} busy={save.busy} onReset={() => setDraft(base)}
        onSave={() => void save.run(async () => { await patchEnv(env.slug, toPatch(draft)); await onSaved(); }, "General settings saved")} />
    </div>
  );
}
