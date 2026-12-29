// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Pause, Pencil, Play, Trash2 } from "lucide-react";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";
import { send } from "../shared";
import { useAccess } from "./access";
import { SuiteEditor } from "./SuiteEditor";
import type { Run, Suite } from "./model";

function DeleteDialog({ suite, onClose, onDeleted }: { suite: Suite; onClose: () => void; onDeleted: () => void }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  async function remove() {
    setBusy(true);
    try {
      await send("DELETE", `/api/quality/suites/${suite.id}`);
      toast.success("Suite deleted");
      onDeleted();
    } catch { /* api() has already shown the failure */
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog title="Delete suite" onClose={onClose}
      description="The suite, its schedule and its run history are removed. Jobs that use it as a quality gate will fail until you pick another suite."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" disabled={typed !== suite.name} loading={busy} onClick={remove}>Delete suite</Button></>}>
      <Field label={<>Type <span className="mono">{suite.name}</span> to confirm</>}>
        <Input wrapperClassName="w-full" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
      </Field>
    </Dialog>
  );
}

/** Run now, edit, pause or resume the schedule, delete. `onChanged` fires after anything that alters the suite or its runs. */
export function SuiteActions({ suite, onChanged, onDeleted }: { suite: Suite; onChanged: () => void; onDeleted: () => void }) {
  const { canWrite } = useAccess();
  const [running, setRunning] = useState(false);
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);

  async function run() {
    setRunning(true);
    try {
      const r = await send<Run>("POST", `/api/quality/suites/${suite.id}/run`);
      const text = r.status === "passed" ? "All checks passed" : r.status === "warning" ? "Passed with warnings" : r.status === "error" ? `Could not run: ${r.error}` : `${r.error_failed} check${r.error_failed === 1 ? "" : "s"} failed`;
      (r.status === "passed" ? toast.success : r.status === "warning" ? toast.warning : toast.error)(`${suite.name}: ${text}`);
      onChanged();
    } catch { /* api() has already shown the failure */
    } finally {
      setRunning(false);
    }
  }

  async function pause() {
    try {
      await send<Suite>("PUT", `/api/quality/suites/${suite.id}`, { paused: !suite.paused });
      toast.success(suite.paused ? "Schedule resumed" : "Schedule paused");
      onChanged();
    } catch { /* api() has already shown the failure */ }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button variant="primary" icon={<Play />} loading={running} disabled={!canWrite} onClick={run}>Run now</Button>
      <Button icon={<Pencil />} disabled={!canWrite || !suite.can_manage} onClick={() => setEditing(true)}>Edit</Button>
      {suite.cron && <Button icon={suite.paused ? <Play /> : <Pause />} disabled={!canWrite || !suite.can_manage} onClick={pause}>{suite.paused ? "Resume schedule" : "Pause schedule"}</Button>}
      <Button variant="danger" icon={<Trash2 />} disabled={!canWrite || !suite.can_manage} onClick={() => setDeleting(true)}>Delete</Button>
      {editing && <SuiteEditor initial={suite} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); onChanged(); }} />}
      {deleting && <DeleteDialog suite={suite} onClose={() => setDeleting(false)} onDeleted={() => { setDeleting(false); onDeleted(); }} />}
    </div>
  );
}
