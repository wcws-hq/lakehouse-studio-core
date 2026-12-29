// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, toast } from "@/components/shell";
import type { DbtRun, Project, RunPreset, RunSettings } from "./types";

const COMMANDS = ["build", "run", "test", "seed", "snapshot", "compile", "source freshness", "docs generate", "parse"];
const SELECTABLE = ["seed", "snapshot", "run", "test", "build", "compile", "source freshness"];
const FULL_REFRESH = ["seed", "run", "build"];

export default function RunDialog({ preset, project, settings, onClose, onStarted }: {
  preset: RunPreset; project: Project | null; settings: RunSettings; onClose: () => void; onStarted: (run: DbtRun) => void;
}) {
  const [command, setCommand] = useState(preset.command);
  const [base, setBase] = useState(preset.base ?? "");
  const [select, setSelect] = useState(preset.select ?? "");
  const [up, setUp] = useState(false);
  const [down, setDown] = useState(false);
  const [exclude, setExclude] = useState("");
  const [fullRefresh, setFullRefresh] = useState(settings.fullRefresh);
  const [vars, setVars] = useState(settings.vars);
  const [threads, setThreads] = useState(settings.threads);
  const [busy, setBusy] = useState(false);

  const selectable = SELECTABLE.includes(command);
  const canRefresh = FULL_REFRESH.includes(command);
  const effectiveSelect = base ? `${up ? "+" : ""}${base}${down ? "+" : ""}` : select;
  const badThreads = threads.trim() !== "" && !(Number.isInteger(Number(threads)) && Number(threads) >= 1 && Number(threads) <= 16);

  const argv = ["dbt", command];
  if (selectable && effectiveSelect.trim()) argv.push("--select", effectiveSelect.trim());
  if (selectable && exclude.trim()) argv.push("--exclude", exclude.trim());
  if (canRefresh && fullRefresh) argv.push("--full-refresh");
  if (vars.trim()) argv.push("--vars", `'${vars.trim()}'`);
  if (threads.trim()) argv.push("--threads", threads.trim());

  async function submit() {
    setBusy(true);
    try {
      const body = {
        command,
        select: selectable && effectiveSelect.trim() ? effectiveSelect.trim() : null,
        exclude: selectable && exclude.trim() ? exclude.trim() : null,
        full_refresh: canRefresh && fullRefresh,
        vars: vars.trim() || null,
        threads: threads.trim() ? Number(threads) : null,
      };
      const run = await api<DbtRun>("/api/dbt/runs", { method: "POST", body: JSON.stringify(body) });
      toast.success(`dbt ${command} started`);
      onStarted(run);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  const projectVars = project ? Object.entries(project.vars) : [];

  return (
    <Dialog title="Run dbt" width={560} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={badThreads} onClick={() => void submit()} loading={busy}>Run</Button></>}>
      <div className="space-y-3 pb-2">
        <Field label="Command">
          <Select<string> className="w-full" value={command} onChange={setCommand} options={COMMANDS.map((c) => ({ value: c, label: `dbt ${c}` }))} aria-label="Command" />
        </Field>
        {selectable && (
          <>
            <Field label="Select" hint="Node selection, for example my_model, +my_model, tag:staging, source:raw.orders. Leave empty for the whole project.">
              <Input className="mono" wrapperClassName="w-full" value={effectiveSelect} readOnly={!!base} onChange={(e) => setSelect(e.target.value)} placeholder="all resources" />
            </Field>
            {base && (
              <div className="flex items-center gap-4">
                <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={up} onChange={(e) => setUp(e.target.checked)} />Include upstream</label>
                <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={down} onChange={(e) => setDown(e.target.checked)} />Include downstream</label>
                <Button size="sm" variant="link" className="ml-auto" onClick={() => { setSelect(effectiveSelect); setBase(""); }}>Edit selector</Button>
              </div>
            )}
            <Field label="Exclude">
              <Input className="mono" wrapperClassName="w-full" value={exclude} onChange={(e) => setExclude(e.target.value)} placeholder="none" />
            </Field>
          </>
        )}
        {canRefresh && <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={fullRefresh} onChange={(e) => setFullRefresh(e.target.checked)} />Full refresh (--full-refresh)</label>}
        <Field label="Vars" hint={projectVars.length ? `Project variables: ${projectVars.map(([k, v]) => `${k} (default ${String(v)})`).join(", ")}` : "YAML or JSON mapping"}>
          <Input className="mono" wrapperClassName="w-full" value={vars} onChange={(e) => setVars(e.target.value)} placeholder="{min_order_amount: 20}" />
        </Field>
        <Field label="Threads" error={badThreads ? "Use a whole number from 1 to 16" : undefined}>
          <Input type="number" min={1} max={16} invalid={badThreads} wrapperClassName="w-44" value={threads} onChange={(e) => setThreads(e.target.value)} placeholder="profile default" />
        </Field>
        <div className="mono overflow-x-auto whitespace-nowrap rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-[12px]"><span className="select-none text-[var(--accent-text)]">$ </span><span className="text-[var(--muted)]">{argv.join(" ")}</span></div>
      </div>
    </Dialog>
  );
}
