// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Select, type SelectOption } from "@/components/shell";
import { statusLabel, whenShort } from "../ui";
import type { RunRecord } from "../types";
import { RUN_KIND_LABEL, isDryRun, refLabel } from "./model";

/** "Process, Oct 15, 9:16 AM, dry run, Failed". */
function runLabel(r: RunRecord): string {
  return [RUN_KIND_LABEL[r.kind], whenShort(r.created_at), isDryRun(r) ? "dry run" : null, r.status === "succeeded" ? null : statusLabel(r.status)].filter(Boolean).join(", ");
}

/** Chooses which run of the document the viewer shows: the newest result by default, or an older one to look at what an earlier version produced. */
export function RunSelector({ runs, value, onChange }: { runs: RunRecord[]; value: string | null; onChange: (id: string) => void }) {
  const options: SelectOption<string>[] = runs.map((r) => ({
    value: r.id, label: runLabel(r),
    description: [r.versions.schema_ref, r.versions.taxonomy_ref, r.versions.policy_ref].filter((x) => x != null).map(refLabel).join(", ") || undefined,
  }));
  return <Select<string> aria-label="Run shown" value={value} options={options} placeholder={runs.length === 0 ? "No runs yet" : "Choose a run"} disabled={runs.length === 0} onChange={onChange} className="w-[280px] max-w-full" menuClassName="min-w-[320px]" />;
}
