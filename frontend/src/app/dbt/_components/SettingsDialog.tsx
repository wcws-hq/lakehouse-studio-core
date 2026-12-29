// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input } from "@/components/shell";
import type { Project, RunSettings } from "./types";

/** Project facts from the dbt manifest and profile, plus the default options every toolbar run starts with. The defaults live in this browser. */
export default function SettingsDialog({ project, settings, onSave, onClose }: { project: Project | null; settings: RunSettings; onSave: (s: RunSettings) => void; onClose: () => void }) {
  const [threads, setThreads] = useState(settings.threads);
  const [vars, setVars] = useState(settings.vars);
  const [fullRefresh, setFullRefresh] = useState(settings.fullRefresh);
  const t = project?.target;
  const bad = threads.trim() !== "" && !(Number.isInteger(Number(threads)) && Number(threads) >= 1 && Number(threads) <= 16);
  const rows: [string, string | null | undefined][] = [
    ["Project", project?.name], ["dbt version", project?.dbt_version], ["Adapter", project?.adapter], ["Profile", t?.profile], ["Target", t?.name],
    ["Schema", t?.schema], ["Warehouse file", t?.path], ["Project folder", t?.project_dir],
  ];
  return (
    <Dialog title="Project settings" width={560} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={bad} onClick={() => { onSave({ threads: threads.trim(), vars: vars.trim(), fullRefresh }); onClose(); }}>Save</Button></>}>
      <div className="space-y-5 pb-2">
        <section>
          <h3 className="mb-2 text-[14px] font-semibold">Project</h3>
          <dl className="grid grid-cols-[140px_1fr] gap-y-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
            {rows.map(([k, v]) => <div key={k} className="contents"><dt className="text-[var(--muted)]">{k}</dt><dd className="mono truncate" title={v ?? ""}>{v ?? "-"}</dd></div>)}
          </dl>
        </section>
        <section className="space-y-3">
          <h3 className="text-[14px] font-semibold">Default run options</h3>
          <p className="text-[var(--muted)]">Used by Run, Run selected and Dry run, and prefilled in the Run dbt dialog.</p>
          <Field label="Threads" error={bad ? "Use a whole number from 1 to 16" : undefined} hint={bad ? undefined : "Leave empty to use the profile default"}>
            <Input type="number" min={1} max={16} invalid={bad} wrapperClassName="w-44" value={threads} onChange={(e) => setThreads(e.target.value)} placeholder="profile default" />
          </Field>
          <Field label="Vars" hint={project && Object.keys(project.vars).length ? `Project variables: ${Object.entries(project.vars).map(([k, v]) => `${k} (default ${String(v)})`).join(", ")}` : "YAML or JSON mapping passed to --vars"}>
            <Input className="mono" wrapperClassName="w-full" value={vars} onChange={(e) => setVars(e.target.value)} placeholder="{min_order_amount: 20}" />
          </Field>
          <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={fullRefresh} onChange={(e) => setFullRefresh(e.target.checked)} />Full refresh (--full-refresh) where the command supports it</label>
        </section>
      </div>
    </Dialog>
  );
}
