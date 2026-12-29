// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog } from "@/components/shell";
import { ConfigRefPicker, cleanRef } from "../ConfigRefPicker";
import { Notice } from "../ui";
import type { ConfigKind, ConfigRef, DocumentRow } from "../types";
import { BATCH_THRESHOLD, type VersionChoice } from "./useDocActions";

const KINDS: ConfigKind[] = ["schema", "taxonomy", "policy"];
const REF_KEY: Record<ConfigKind, keyof VersionChoice> = { schema: "schema_ref", taxonomy: "taxonomy_ref", policy: "policy_ref" };

/** Choose a schema, taxonomy and policy version and run the documents again. Results from earlier runs are not reused. */
export function RerunDialog({ docs, projectId, canRun, onClose, onRun }: {
  docs: DocumentRow[];
  projectId: string;
  canRun: boolean;
  onClose: () => void;
  onRun: (choice: VersionChoice) => Promise<boolean>;
}) {
  const [picks, setPicks] = useState<Record<ConfigKind, ConfigRef | null>>({ schema: null, taxonomy: null, policy: null });
  const [busy, setBusy] = useState(false);
  const noun = docs.length === 1 ? "document" : "documents";

  async function run() {
    const choice: VersionChoice = {};
    for (const kind of KINDS) {
      const ref = cleanRef(picks[kind]);
      if (ref) choice[REF_KEY[kind]] = ref;
    }
    setBusy(true);
    const started = await onRun(choice);
    if (started) onClose(); else setBusy(false);
  }

  return (
    <Dialog title={`Re-run ${docs.length} ${noun}`} width={600} onClose={() => { if (!busy) onClose(); }}
      description="Runs the documents again with the versions you choose. Earlier results are kept and are not reused."
      footer={(
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={!canRun} title={canRun ? undefined : "Your role cannot run documents"} onClick={() => void run()}>Re-run {docs.length} {noun}</Button>
        </>
      )}>
      <div className="flex flex-col gap-3">
        {KINDS.map((kind) => (
          <ConfigRefPicker key={kind} kind={kind} projectId={projectId} value={picks[kind]} noneLabel="Project default" onChange={(v) => setPicks((cur) => ({ ...cur, [kind]: v }))} />
        ))}
        <p className="text-[12px] text-[var(--muted)]">Leave a kind on the project default to keep what the project uses today.</p>
        {docs.length > BATCH_THRESHOLD && <Notice tone="info">More than {BATCH_THRESHOLD} documents run as one batch, so you can follow progress and cancel it on the Batches tab.</Notice>}
      </div>
    </Dialog>
  );
}
