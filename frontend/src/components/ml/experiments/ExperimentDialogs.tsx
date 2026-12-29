// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import { EXPERIMENT_TYPE_LABEL, type Experiment, type ExperimentType } from "./types";

const TYPE_OPTIONS = (Object.keys(EXPERIMENT_TYPE_LABEL) as ExperimentType[]).map((value) => ({ value, label: EXPERIMENT_TYPE_LABEL[value] }));

export function CreateExperimentDialog({ initialType = "machine_learning", onClose, onCreated }: { initialType?: ExperimentType; onClose: () => void; onCreated: (e: Experiment) => void }) {
  const [name, setName] = useState("");
  const [type, setType] = useState<ExperimentType>(initialType);
  const [description, setDescription] = useState("");
  const [location, setLocation] = useState("");
  const [busy, setBusy] = useState(false);

  const inflight = useRef(false); // a fast double click must not send the request twice
  async function submit() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      const e = await api<Experiment>("/api/experiments", { method: "POST", body: JSON.stringify({ name: name.trim(), type, description: description.trim(), artifact_location: location.trim() || null }) });
      toast.success("Experiment created");
      onCreated(e);
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  return (
    <Dialog title="Create experiment" onClose={onClose} width={520}
      description={type === "agents" ? "Build and improve GenAI apps and agents with MLflow tracing and evaluation." : "Keep track of your machine learning runs, metrics and models."}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!name.trim()}>Create</Button>
      </>}>
      <div className="space-y-4">
        <Field label="Name" required>
          <Input autoFocus placeholder="Experiment name" value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === "Enter" && name.trim() && !busy && submit()} wrapperClassName="w-full" />
        </Field>
        <Field label="Type">
          <Select<ExperimentType> aria-label="Experiment type" value={type} onChange={setType} options={TYPE_OPTIONS} className="w-full" />
        </Field>
        <Field label="Description">
          <TextArea rows={3} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What this experiment tracks (optional)" />
        </Field>
        <Field label="Artifact location" hint="Leave empty to use the tracking server default. A custom location must start with mlflow-artifacts:/.">
          <Input value={location} onChange={(e) => setLocation(e.target.value)} placeholder="Default" wrapperClassName="w-full" />
        </Field>
      </div>
    </Dialog>
  );
}

export function RenameExperimentDialog({ experiment, onClose, onRenamed }: { experiment: Experiment; onClose: () => void; onRenamed: () => void }) {
  const [name, setName] = useState(experiment.name);
  const [busy, setBusy] = useState(false);

  const inflight = useRef(false);
  async function submit() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try { await api(`/api/experiments/${encodeURIComponent(experiment.experiment_id)}`, { method: "PATCH", body: JSON.stringify({ name: name.trim() }) }); toast.success("Experiment renamed"); onRenamed(); }
    catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  return (
    <Dialog title="Rename experiment" onClose={onClose}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!name.trim() || name.trim() === experiment.name}>Rename</Button>
      </>}>
      <div className="space-y-3">
        <Field label="Name">
          <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === "Enter" && name.trim() && !busy && submit()} wrapperClassName="w-full" />
        </Field>
      </div>
    </Dialog>
  );
}

export function EditDescriptionDialog({ experiment, onClose, onSaved }: { experiment: Experiment; onClose: () => void; onSaved: () => void }) {
  const [text, setText] = useState(experiment.description);
  const [busy, setBusy] = useState(false);

  const inflight = useRef(false);
  async function submit() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try { await api(`/api/experiments/${encodeURIComponent(experiment.experiment_id)}`, { method: "PATCH", body: JSON.stringify({ description: text }) }); toast.success("Description saved"); onSaved(); }
    catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  return (
    <Dialog title="Edit description" onClose={onClose}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={text === experiment.description}>Save</Button>
      </>}>
      <div className="space-y-3">
        <TextArea autoFocus rows={5} aria-label="Description" value={text} onChange={(e) => setText(e.target.value)} placeholder="Describe what this experiment tracks" />
      </div>
    </Dialog>
  );
}
