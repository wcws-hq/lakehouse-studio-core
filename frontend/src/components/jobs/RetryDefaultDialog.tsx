// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, toast } from "@/components/shell";
import { RetryPolicyEditor, retryErrors, type RetryPolicy } from "@/components/retry/RetryPolicyEditor";
import { jobDefaultOf, jobDefaultPolicy } from "./retryAdapter";
import { Segmented } from "./ui";
import type { Draft } from "./draft";
import type { Job } from "./types";

/** Edit the retry policy that tasks without their own retry settings inherit. */
export function RetryDefaultDialog({ job, onSave, onClose }: { job: Job; onSave: (patch: Partial<Draft>) => Promise<void>; onClose: () => void }) {
  const [enabled, setEnabled] = useState(job.default_retry !== null);
  const [policy, setPolicy] = useState<RetryPolicy>(() => jobDefaultPolicy(job.default_retry));
  const [busy, setBusy] = useState(false);
  const invalid = enabled && retryErrors(policy, "retries").length > 0;

  async function save() {
    setBusy(true);
    try {
      await onSave({ default_retry: enabled ? jobDefaultOf(policy) : null });
      toast.success("Default retry policy saved");
      onClose();
    } catch (e) { toast.error(e); setBusy(false); }
  }

  return (
    <Dialog title="Default retry policy" width={640} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={save} loading={busy} disabled={invalid}>Save</Button></>}>
      <p className="mb-3">Tasks set to Job default use this policy when an attempt fails. A task can override it with its own retry settings.</p>
      <div className="mb-3">
        <Segmented<"none" | "custom"> label="Default retry policy" value={enabled ? "custom" : "none"} onChange={(v) => setEnabled(v === "custom")}
          options={[{ value: "none", label: "No default (do not retry)" }, { value: "custom", label: "Custom" }]} />
      </div>
      {enabled && <RetryPolicyEditor unit="retries" idPrefix="job-retry" showTimeoutToggle value={policy} onChange={setPolicy} />}
    </Dialog>
  );
}
