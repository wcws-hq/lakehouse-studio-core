// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import { useHasPermission } from "@/components/auth/session";
import { useFetch } from "@/components/admin/ui";
import { ErrorBox, Segmented } from "@/components/ml/ui";
import type { AgentsStatus, EvalRun, EvalSetSummary } from "./types";
import { ChatSetup } from "./ui";

type Kind = "agent" | "model";

export default function NewRunDialog({ status, presetSetId, onClose, onCreated }: {
  status: AgentsStatus; presetSetId?: string; onClose: () => void; onCreated: (run: EvalRun) => void;
}) {
  const sets = useFetch<{ items: EvalSetSummary[] }>("/api/evals/sets");
  const agents = useFetch<{ items: { name: string }[] }>("/api/agents");
  const [setId, setSetId] = useState(presetSetId ?? "");
  const [kind, setKind] = useState<Kind>("agent");
  const [target, setTarget] = useState("");
  const [judge, setJudge] = useState("auto");
  const [name, setName] = useState("");
  const [criteria, setCriteria] = useState("");
  const [busy, setBusy] = useState(false);
  const canRun = useHasPermission("code.execute");
  const inflight = useRef(false);

  const targets = kind === "agent" ? (agents.data?.items ?? []).map((a) => a.name) : status.models.map((m) => m.alias);
  const loadingTargets = kind === "agent" && !agents.data && !agents.error;
  const chosenSet = sets.data?.items.find((s) => s.id === setId);

  async function start() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      const run = await api<EvalRun>("/api/evals/runs", { method: "POST", body: JSON.stringify({
        set_id: setId, target: { kind, name: target }, judge_model: judge, name: name.trim() || undefined, criteria: criteria.trim() || undefined,
      }) });
      toast.success("Run started");
      onCreated(run);
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  return (
    <Dialog title="New eval run" width={560} onClose={() => { if (!busy) onClose(); }}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!canRun || !status.chat_ready || !setId || !target || (chosenSet?.row_count === 0)} title={canRun ? undefined : "Starting an evaluation needs the code.execute permission: ask a workspace administrator to add it to your role."} onClick={start}>Start run</Button></>}>
      {!status.chat_ready ? <ChatSetup status={status} /> : (
        <div className="space-y-4">
          {sets.error && <ErrorBox>{sets.error}</ErrorBox>}
          <Field label="Eval set" required error={chosenSet?.row_count === 0 ? "This set has no rows." : undefined}>
            <Select className="w-full" value={setId} onChange={setSetId} aria-label="Eval set" disabled={!!presetSetId} placeholder={sets.data ? (sets.data.items.length ? "Select a set" : "No eval sets yet") : "Loading..."}
              options={(sets.data?.items ?? []).map((s) => ({ value: s.id, label: s.name, description: `${s.row_count} rows` }))} />
          </Field>
          <div>
            <div className="mb-1 font-semibold">Target</div>
            <Segmented value={kind} onChange={(k) => { setKind(k); setTarget(""); }} options={[{ value: "agent", label: "Agent" }, { value: "model", label: "Model" }]} />
          </div>
          <Field label={kind === "agent" ? "Agent" : "Model"} required error={agents.error && kind === "agent" ? agents.error : undefined}
            hint={kind === "agent" ? "An agent from the Agents tab. Each row is its input." : "A chat model from the AI Gateway. Each row is its prompt."}>
            <Select className="w-full" value={target} onChange={setTarget} aria-label={kind === "agent" ? "Agent" : "Model"}
              placeholder={loadingTargets ? "Loading..." : targets.length ? `Select ${kind === "agent" ? "an agent" : "a model"}` : kind === "agent" ? "No agents yet" : "No chat models"}
              options={targets.map((t) => ({ value: t, label: t }))} />
          </Field>
          <Field label="Judge model" hint="Grades every answer from 1 to 5. A score of 4 or more counts as a pass.">
            <Select className="w-full" value={judge} onChange={setJudge} aria-label="Judge model"
              options={[{ value: "auto", label: "Auto" }, ...status.models.map((m) => ({ value: m.alias, label: m.alias, description: m.provider }))]} />
          </Field>
          <Field label="Criteria" hint="Optional grading instruction applied to every row, on top of each row's rubric.">
            <TextArea rows={3} value={criteria} onChange={(e) => setCriteria(e.target.value)} placeholder="Answers must be concise and cite the source table." />
          </Field>
          <Field label="Run name" hint="Optional label shown in the runs list."><Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
        </div>
      )}
    </Dialog>
  );
}
