// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Sparkles } from "lucide-react";
import { Chip, Field, Select, TextArea, type SelectOption } from "@/components/shell";
import { Toggle } from "@/components/admin/ui";
import type { Policy } from "../types";
import { Card, Notice, fmtPct } from "../ui";
import { usePolicyEnv } from "./env";
import { Labeled } from "./FormBits";
import { ACTION_META, LLM_ACTIONS } from "./model";

/** The model assisted part of a policy: when the rules leave a document undecided, a model may suggest one of the allowed actions. */
export function LlmDecisionCard({ llm, onChange }: { llm: Policy["llm"]; onChange: (next: Policy["llm"]) => void }) {
  const { readOnly, models } = usePolicyEnv();
  const available = models.data?.chat ?? [];
  const options: SelectOption[] = [{ value: "", label: "Default model of Document Intelligence" }, ...available.map((m) => ({ value: m, label: m }))];
  if (llm.model && !available.includes(llm.model)) options.push({ value: llm.model, label: `${llm.model} (not available now)` });
  const set = (patch: Partial<Policy["llm"]>) => onChange({ ...llm, ...patch });

  return (
    <Card title="Model decision" icon={<Sparkles />} hue="violet" hint="Optional second opinion when the rules do not settle a document."
      actions={<Toggle checked={llm.enabled} disabled={readOnly} label="Consult a model" onChange={(enabled) => set({ enabled })} />}>
      <div className="flex flex-col gap-4">
        <p className="text-[var(--muted)]">
          The rules always run first. The model is consulted only when no rule decided the outcome, or when the overall confidence is below the threshold you set here.
          It may only choose one of the allowed actions, and its reasoning is stored with the decision. The workspace&apos;s external model setting applies: a model
          outside the workspace is used only when that is allowed; otherwise the model is not consulted and the decision records why.
        </p>
        {llm.enabled && (
          <>
            <Field label={`Consult when confidence is below ${fmtPct(llm.when_confidence_below)}`} hint="Also consulted whenever no rule fired.">
              <input type="range" min={0} max={1} step={0.05} value={llm.when_confidence_below} disabled={readOnly} aria-label="Confidence threshold for the model"
                onChange={(e) => set({ when_confidence_below: Number(e.target.value) })} className="w-full max-w-[420px] cursor-pointer accent-[var(--accent)] disabled:cursor-not-allowed" />
            </Field>
            <Labeled label="Actions the model may choose" hint="Only actions that stay inside the review workflow are offered.">
              <div className="flex flex-wrap gap-2">
                {LLM_ACTIONS.map((t) => {
                  const on = llm.allowed_actions.includes(t);
                  return (
                    <Chip key={t} selected={on} disabled={readOnly}
                      onClick={() => set({ allowed_actions: on ? llm.allowed_actions.filter((x) => x !== t) : LLM_ACTIONS.filter((x) => x === t || llm.allowed_actions.includes(x)) })}>
                      {ACTION_META[t].label}
                    </Chip>
                  );
                })}
              </div>
            </Labeled>
            {llm.allowed_actions.length === 0 && <Notice tone="warn">No action is allowed, so the model has nothing to choose from. Select at least one.</Notice>}
            <Field label="Instructions" hint="Guidance for the model: what counts as acceptable, what to escalate.">
              <TextArea rows={4} value={llm.instructions} disabled={readOnly} placeholder="Approve only when every required field is present and consistent." onChange={(e) => set({ instructions: e.target.value })} />
            </Field>
            <Labeled label="Model" hint={models.error ? `The model list could not be loaded (${models.error}).` : undefined}>
              <Select aria-label="Model" value={llm.model ?? ""} options={options} disabled={readOnly || models.data === null} className="max-w-[420px]" onChange={(m) => set({ model: m === "" ? null : m })} />
            </Labeled>
            {models.data && available.length === 0 && (
              <Notice tone="warn">No model can be used for documents right now{models.data.chatError ? `: ${models.data.chatError}` : "."} The model decision is skipped until one is available.</Notice>
            )}
            {models.data && !models.data.allowExternal && available.length > 0 && (
              <Notice tone="info">External models are switched off for this workspace. Only models that documents may be sent to are listed.</Notice>
            )}
          </>
        )}
      </div>
    </Card>
  );
}
