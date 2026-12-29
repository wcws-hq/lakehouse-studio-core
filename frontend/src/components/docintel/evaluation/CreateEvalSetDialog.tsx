// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, TextArea, toast } from "@/components/shell";
import { send } from "../api";
import type { ConfigRef, EvalSetRecord, EvalThresholds } from "../types";
import { ConfigRefPicker, cleanRef } from "../ConfigRefPicker";
import { EMPTY_THRESHOLDS, ThresholdsEditor, thresholdsValid, useSchemaFields } from "./shared";

/** Creates an evaluation set (name, what it is measured with, the gate) and hands back the new record. Examples are added on the set's page. */
export function CreateEvalSetDialog({ projectId, onClose, onCreated }: { projectId: string; onClose: () => void; onCreated: (set: EvalSetRecord) => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [schemaRef, setSchemaRef] = useState<ConfigRef | null>(null);
  const [taxonomyRef, setTaxonomyRef] = useState<ConfigRef | null>(null);
  const [thresholds, setThresholds] = useState<EvalThresholds>(EMPTY_THRESHOLDS);
  const [busy, setBusy] = useState(false);
  const schema = useSchemaFields(schemaRef);
  const valid = name.trim().length > 0 && thresholdsValid(thresholds);

  async function create() {
    setBusy(true);
    try {
      const made = await send<EvalSetRecord>("POST", "/api/docintel/eval/sets", {
        name: name.trim(), project_id: projectId, description, schema_ref: cleanRef(schemaRef), taxonomy_ref: cleanRef(taxonomyRef), thresholds,
      });
      toast.success(`Created evaluation set ${made.name}`);
      onCreated(made);
    } catch { setBusy(false); }
  }

  return (
    <Dialog title="New evaluation set" width={680} onClose={() => { if (!busy) onClose(); }}
      description="A set is a group of documents with the answers you expect. Runs measure an extraction schema and a taxonomy against them."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={create}>Create set</Button></>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void create(); }}>
        <Field label="Name" required hint="Shown in lists and in every run of this set."><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} autoFocus /></Field>
        <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} maxLength={1000} /></Field>
        <div className="grid gap-4 md:grid-cols-2">
          <ConfigRefPicker kind="schema" projectId={projectId} value={schemaRef} onChange={setSchemaRef} noneLabel="No schema (labels only)" hint="Fields are scored against this schema." />
          <ConfigRefPicker kind="taxonomy" projectId={projectId} value={taxonomyRef} onChange={setTaxonomyRef} noneLabel="No taxonomy (fields only)" hint="Labels are scored against this taxonomy." />
        </div>
        <div className="flex flex-col gap-2 border-t border-[var(--divider)] pt-4">
          <div>
            <div className="font-medium">Gate</div>
            <div className="text-[12px] text-[var(--muted)]">A run passes when every filled check is met. Leave a check empty to skip it. You can change the gate later.</div>
          </div>
          <ThresholdsEditor value={thresholds} onChange={setThresholds} fieldNames={schema.fields?.map((f) => f.name)} />
        </div>
      </form>
    </Dialog>
  );
}
