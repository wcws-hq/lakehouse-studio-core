// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, toast } from "@/components/shell";
import { useFetch } from "@/components/ml/ui";
import { NAME_RULES, validModelName } from "@/components/ml/models/shared";
import { ErrorState } from "./parts";
import { enc, type RunDetailData } from "./types";

const NEW = "";

/** Register one of a run's logged models as a new version of an existing or new registered model. */
export function RegisterModelDialog({ run, modelId: initialModel, onClose, onRegistered }: { run: RunDetailData; modelId?: string | null; onClose: () => void; onRegistered: () => void }) {
  const existing = useFetch<{ items: { name: string }[] }>("/api/models");
  const [target, setTarget] = useState(NEW);
  const [newName, setNewName] = useState("");
  const [modelId, setModelId] = useState(initialModel && run.models.some((m) => m.model_id === initialModel) ? initialModel : run.models[0]?.model_id ?? "");
  const [busy, setBusy] = useState(false);
  const names = existing.data?.items.map((m) => m.name) ?? [];
  const name = target === NEW ? newName.trim() : target;
  const clash = target === NEW && names.includes(name);
  const invalid = target === NEW && name !== "" && !validModelName(name);

  const inflight = useRef(false); // a fast double click must not register two versions
  async function submit() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      const v = await api<{ version: string }>(`/api/models/${enc(name)}/versions`, { method: "POST", body: JSON.stringify({ run_id: run.run_id, model_id: modelId }) });
      toast.success(`Registered ${name} version ${v.version}`, { action: { label: "View version", href: `/models/${enc(name)}/versions/${v.version}` } });
      onRegistered();
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  const canSubmit = !busy && !!name && !!modelId && !clash && !invalid;
  return (
    <Dialog title="Register model" description="Add a logged model of this run to the model registry." onClose={() => { if (!busy) onClose(); }} width={520} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" onClick={submit} loading={busy} disabled={!canSubmit}>Register</Button>
    </>}>
      <div className="space-y-4">
        {existing.error && <ErrorState compact title="Could not list registered models" message={existing.error} onRetry={existing.reload} />}
        {run.models.length > 1 && (
          <Field label="Logged model">
            <Select className="w-full" value={modelId} onChange={setModelId} options={run.models.map((m) => ({ value: m.model_id, label: m.name ?? m.model_id }))} />
          </Field>
        )}
        <Field label="Model" hint={target === NEW ? "A new registered model is created with this run's model as version 1." : "The run's model is added as the next version of this registered model."}>
          <Select className="w-full" value={target} onChange={setTarget} options={[{ value: NEW, label: "Create new model" }, ...names.map((n) => ({ value: n, label: n }))]} />
        </Field>
        {target === NEW && (
          <Field label="Model name" error={clash ? "A model with this name already exists. Select it above to add a version." : invalid ? NAME_RULES : undefined}
            hint="Three-level names (catalog.schema.model) group models by catalog and schema.">
            <Input autoFocus wrapperClassName="w-full" value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="catalog.schema.model" invalid={clash || invalid}
              onKeyDown={(e) => e.key === "Enter" && canSubmit && submit()} />
          </Field>
        )}
      </div>
    </Dialog>
  );
}
