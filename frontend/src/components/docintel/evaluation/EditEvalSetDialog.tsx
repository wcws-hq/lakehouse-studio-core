// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, TextArea, toast } from "@/components/shell";
import { send } from "../api";
import type { ConfigRef, EvalSetRecord } from "../types";
import { ConfigRefPicker, cleanRef } from "../ConfigRefPicker";

/** Renames a set and changes the schema and taxonomy its runs use by default. Existing runs keep the versions they recorded. */
export function EditEvalSetDialog({ set, onClose, onSaved }: { set: EvalSetRecord; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(set.name);
  const [description, setDescription] = useState(set.description);
  const [schemaRef, setSchemaRef] = useState<ConfigRef | null>(set.schema_ref);
  const [taxonomyRef, setTaxonomyRef] = useState<ConfigRef | null>(set.taxonomy_ref);
  const [busy, setBusy] = useState(false);
  const valid = name.trim().length > 0;

  async function save() {
    setBusy(true);
    try {
      await send("PUT", `/api/docintel/eval/sets/${encodeURIComponent(set.id)}`, { name: name.trim(), description, schema_ref: cleanRef(schemaRef), taxonomy_ref: cleanRef(taxonomyRef) });
      toast.success("Saved the evaluation set");
      onSaved();
    } catch { setBusy(false); }
  }

  return (
    <Dialog title="Edit evaluation set" width={620} onClose={() => { if (!busy) onClose(); }}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={save}>Save</Button></>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void save(); }}>
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} autoFocus /></Field>
        <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} maxLength={1000} /></Field>
        <div className="grid gap-4 md:grid-cols-2">
          <ConfigRefPicker kind="schema" projectId={set.project_id} value={schemaRef} onChange={setSchemaRef} noneLabel="No schema (labels only)" clearable={false} hint={set.schema_ref ? "A schema can be changed, not removed." : undefined} />
          <ConfigRefPicker kind="taxonomy" projectId={set.project_id} value={taxonomyRef} onChange={setTaxonomyRef} noneLabel="No taxonomy (fields only)" clearable={false} hint={set.taxonomy_ref ? "A taxonomy can be changed, not removed." : undefined} />
        </div>
      </form>
    </Dialog>
  );
}
