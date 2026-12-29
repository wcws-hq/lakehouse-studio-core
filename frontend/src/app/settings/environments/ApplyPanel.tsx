// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Rocket, TestTubeDiagonal } from "lucide-react";
import { Toggle } from "@/components/admin/ui";
import { Button, Field, Input } from "@/components/shell";
import type { TargetRules } from "@/components/env/types";
import { Panel } from "./Panel";

export type ApplyDraft = { dryRun: boolean; note: string; confirm: string };

/** Options and the Apply button of a promotion: dry run, note and the typed confirmation a protected target asks for. */
export function ApplyPanel({ draft, onDraft, rules, targetName, selectedCount, busy, onApply }: {
  draft: ApplyDraft; onDraft: (d: ApplyDraft) => void; rules: TargetRules; targetName: string; selectedCount: number; busy: boolean; onApply: () => void;
}) {
  const needsTyped = rules.protected && rules.require_confirm && !draft.dryRun;
  const typedOk = !needsTyped || draft.confirm === targetName;
  const blocked = !!rules.blocked_reason;
  return (
    <Panel title="Apply" description={`Run the promotion into ${targetName}.`} icon={<Rocket />} hue="violet">
      <div className="flex flex-col gap-4">
        <div className="flex items-center justify-between gap-6">
          <div>
            <div className="flex items-center gap-1.5 text-[13px] font-semibold"><TestTubeDiagonal size={14} className="text-[var(--accent-3)]" aria-hidden />Dry run</div>
            <div className="text-[13px] text-[var(--muted)]">Check what would happen without changing {targetName}.</div>
          </div>
          <Toggle label="Dry run" checked={draft.dryRun} onChange={(v) => onDraft({ ...draft, dryRun: v })} />
        </div>
        <Field label="Note" hint="Shown in the promotion history.">
          <Input aria-label="Note" value={draft.note} onChange={(e) => onDraft({ ...draft, note: e.target.value })} />
        </Field>
        {needsTyped && (
          <Field label={`Type ${targetName} to confirm`} hint={`${targetName} is protected and asks for confirmation before changes.`}>
            <Input aria-label="Target environment name" autoComplete="off" value={draft.confirm} placeholder={targetName} onChange={(e) => onDraft({ ...draft, confirm: e.target.value })} />
          </Field>
        )}
        <div>
          <Button variant="primary" icon={draft.dryRun ? <TestTubeDiagonal /> : <Rocket />} disabled={blocked || selectedCount === 0 || !typedOk} loading={busy}
            title={blocked ? (rules.blocked_reason ?? undefined) : selectedCount === 0 ? "Select at least one item" : undefined} onClick={onApply}>
            {busy ? "Working" : draft.dryRun ? `Run dry run for ${selectedCount} item${selectedCount === 1 ? "" : "s"}` : `Apply ${selectedCount} item${selectedCount === 1 ? "" : "s"} to ${targetName}`}
          </Button>
        </div>
      </div>
    </Panel>
  );
}
