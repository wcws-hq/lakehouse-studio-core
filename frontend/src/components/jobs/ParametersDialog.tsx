// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, toast } from "@/components/shell";
import { KeyValueRows, type KV } from "./KeyValueRows";
import { ErrorBox } from "./extra";
import { PARAM_NAME_PATTERN, type Draft } from "./draft";
import type { Job } from "./types";

/** Define the job's parameters: a name and a default value each. Tasks read them as {{job.parameters.name}}. */
export function ParametersDialog({ job, onSave, onClose }: { job: Job; onSave: (patch: Partial<Draft>) => Promise<void>; onClose: () => void }) {
  const [rows, setRows] = useState<KV[]>(() => (job.parameters.length ? job.parameters.map((p) => ({ key: p.name, value: p.default })) : [{ key: "", value: "" }]));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    const named = rows.filter((r) => r.key.trim());
    const bad = named.find((r) => !PARAM_NAME_PATTERN.test(r.key.trim()));
    if (bad) { setError(`Parameter name '${bad.key}' may use letters, digits, '_' and '-' only.`); return; }
    const dup = named.find((r, i) => named.findIndex((o) => o.key.trim() === r.key.trim()) !== i);
    if (dup) { setError(`Parameter '${dup.key.trim()}' is defined twice.`); return; }
    setBusy(true); setError(null);
    try {
      await onSave({ parameters: named.map((r) => ({ name: r.key.trim(), default: r.value })) });
      toast.success("Job parameters saved");
      onClose();
    } catch (e) { toast.error(e); setBusy(false); }
  }

  return (
    <Dialog title="Job parameters" width={880} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={save} loading={busy}>Save</Button></>}>
      <p className="mb-3">Add job parameters that tasks can reference as {"{{job.parameters.name}}"} in SQL, dbt variables, shell commands, notebook parameters and conditions. Notebook tasks also receive them as widget values, and Python tasks as the dict job_parameters.</p>
      <div className="mb-1 grid grid-cols-[240px_1fr] gap-2 font-semibold"><span>Key</span><span>Value</span></div>
      <KeyValueRows rows={rows} onChange={setRows} addLabel="Add parameter" secrets />
      {error && <div className="mt-3"><ErrorBox>{error}</ErrorBox></div>}
    </Dialog>
  );
}
