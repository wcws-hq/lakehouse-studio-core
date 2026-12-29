// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { useHasPermission } from "@/components/auth/session";
import { Button, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import type { Pool, RunKind } from "./types";

const KINDS: { value: RunKind; label: string; field: string; placeholder: string }[] = [
  { value: "sql", label: "SQL", field: "SQL statement", placeholder: "select 1 as one" },
  { value: "shell", label: "Shell", field: "Shell command", placeholder: "echo hello && python --version" },
  { value: "python", label: "Python", field: "Python script", placeholder: "print('hello')" },
  { value: "dbt", label: "dbt", field: "", placeholder: "" },
];
const DBT_COMMANDS = ["build", "run", "seed", "test", "compile", "snapshot"].map((c) => ({ value: c, label: `dbt ${c}` }));

/** Start a SQL, shell, Python or dbt run on the pool. Calls onStarted with the new run id. */
export default function RunNowDialog({ pool, onStarted, onClose }: { pool: Pool; onStarted: (runId: number) => void; onClose: () => void }) {
  const [kind, setKind] = useState<RunKind>("shell");
  const [body, setBody] = useState("");
  const [dbtCommand, setDbtCommand] = useState("build");
  const [select, setSelect] = useState("");
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const spec = KINDS.find((k) => k.value === kind)!;
  const canCode = useHasPermission("code.execute");
  const canShell = useHasPermission("shell.execute");
  const denied = kind === "sql" ? null
    : !canCode ? "Running Python, dbt or a shell command on a pool needs the code.execute permission. Ask an admin to add it to your role."
    : kind === "shell" && !canShell ? "Running a shell command needs the shell.execute permission. Ask an admin to add it to your role." : null;
  const run = async () => {
    if (inflight.current) return;
    inflight.current = true;
    const config = kind === "sql" ? { statement: body } : kind === "shell" ? { command: body }
      : kind === "python" ? { code: body } : { command: dbtCommand, ...(select.trim() ? { select: select.trim() } : {}) };
    setBusy(true);
    try {
      const r = await api<{ run_id: number }>(`/api/serverless/pools/${pool.id}/run`, { method: "POST", body: JSON.stringify({ kind, config }) });
      toast.success("Run started", { description: pool.name });
      onStarted(r.run_id);
    } catch (e) {
      toast.error(e);
      inflight.current = false;
      setBusy(false);
    }
  };

  return (
    <Dialog title="Run something" onClose={onClose} width={620} dismissOnBackdrop={false}
      description={`Runs on ${pool.name}. Starts a worker if none is warm${pool.kind === "local" ? " on this machine" : pool.kind === "host" ? " on the SSH host" : ""}.`}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={denied !== null} title={denied ?? undefined} onClick={run}>Run</Button>
      </>}>
      <div className="flex flex-col gap-4">
        <Field label="Type">
          <Select value={kind} onChange={setKind} aria-label="Run type" className="w-full" options={KINDS.map((k) => ({ value: k.value, label: k.label }))} />
        </Field>
        {kind === "dbt" ? (
          <>
            <Field label="dbt command"><Select value={dbtCommand} onChange={setDbtCommand} options={DBT_COMMANDS} aria-label="dbt command" className="w-full" /></Field>
            <Field label="Select (optional)" hint="Passed to --select, for example my_model+ or tag:daily."><Input value={select} onChange={(e) => setSelect(e.target.value)} /></Field>
          </>
        ) : (
          <Field label={spec.field}><TextArea value={body} onChange={(e) => setBody(e.target.value)} placeholder={spec.placeholder} rows={8} className="font-mono" /></Field>
        )}
      </div>
    </Dialog>
  );
}
