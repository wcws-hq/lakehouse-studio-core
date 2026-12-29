// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { RotateCcw, Save } from "lucide-react";
import { Button, toast } from "@/components/shell";
import { send } from "../api";
import { Card, Notice } from "../ui";
import type { EvalSetRecord, EvalThresholds } from "../types";
import { ThresholdsEditor, thresholdsValid, useSchemaFields } from "./shared";

/** The Thresholds tab: the gate of a set. A run passes when every filled check is met, and the result is what a CI job or a release step reads. */
export function ThresholdsTab({ set, canManage, onSaved }: { set: EvalSetRecord; canManage: boolean; onSaved: () => void }) {
  const stored = JSON.stringify(set.thresholds);
  const [draft, setDraft] = useState<EvalThresholds>(set.thresholds);
  const [base, setBase] = useState(stored);
  const [saving, setSaving] = useState(false);
  const schema = useSchemaFields(set.schema_ref);

  // A set reloaded after a save (or changed elsewhere) replaces the form when nothing is being edited.
  if (base !== stored && JSON.stringify(draft) === base) { setDraft(set.thresholds); setBase(stored); }
  const dirty = JSON.stringify(draft) !== base;
  const valid = thresholdsValid(draft);

  async function save() {
    setSaving(true);
    try {
      await send("PUT", `/api/docintel/eval/sets/${encodeURIComponent(set.id)}`, { thresholds: draft });
      toast.success("Saved the gate");
      setBase(JSON.stringify(draft));
      onSaved();
    } finally { setSaving(false); }
  }

  return (
    <div className="flex max-w-[860px] flex-col gap-4">
      {!canManage && <Notice tone="info">Your role can read the gate but not change it.</Notice>}
      <Card title="Gate" hint="Fill the checks that must hold for a run to pass. Empty checks are skipped."
        actions={<>
          <Button icon={<RotateCcw />} disabled={!dirty || saving} onClick={() => setDraft(JSON.parse(base) as EvalThresholds)}>Discard</Button>
          <Button variant="primary" icon={<Save />} loading={saving} disabled={!dirty || !valid || !canManage} onClick={save}>Save gate</Button>
        </>}>
        <ThresholdsEditor value={draft} onChange={setDraft} fieldNames={schema.fields?.map((f) => f.name)} disabled={!canManage} />
        {!valid && <div role="alert" className="mt-3 text-[12px] text-[var(--err)]">A share must be between 0 and 100 percent and the latency at least 1 ms.</div>}
      </Card>
    </div>
  );
}
