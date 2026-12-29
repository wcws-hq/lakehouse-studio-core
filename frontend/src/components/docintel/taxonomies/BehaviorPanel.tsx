// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { FileQuestion, SlidersHorizontal } from "lucide-react";
import { Field, Input, Select, TextArea } from "@/components/shell";
import { Toggle } from "@/components/ingestion/parts";
import type { ConfigCtx } from "../ConfigEditorFrame";
import type { Taxonomy, UnknownPolicy } from "../types";
import { Card, Notice, fmtPct } from "../ui";
import { OptionCards, Slider } from "./controls";
import type { LabelSpec } from "../types";
import { SEP } from "./tree";

const SCOPES: { value: Taxonomy["scope"]; label: string; text: string }[] = [
  { value: "document", label: "Whole document", text: "One result for the document as a whole." },
  { value: "page", label: "Each page", text: "Every page is classified on its own, in addition to the document result. Useful for scanned bundles of mixed pages." },
  { value: "field", label: "Extracted fields", text: "Chosen fields of an extraction (for example a free-text reason) are classified instead of the document." },
];

const UNKNOWN_MODES: { value: UnknownPolicy["mode"]; title: string; description: string }[] = [
  { value: "label", title: "Use a fallback label", description: "When nothing is confident enough, the result is the fallback label below and counts as unknown." },
  { value: "review", title: "Send to review", description: "The best guess is kept but the document is flagged so a person confirms or corrects it." },
  { value: "drop", title: "Return no label", description: "The result has no label at all. Downstream rules decide what to do with an unlabeled document." },
];

/** Every label and group path of the tree, lower case: the names the unknown label may not take. */
function allPaths(labels: LabelSpec[], prefix = ""): string[] {
  return labels.flatMap((l) => { const p = prefix ? `${prefix}${SEP}${l.name}` : l.name; return [p.toLowerCase(), ...allPaths(l.children, p)]; });
}

/** Taxonomy level settings: name, instructions, how many labels, scope, examples in the prompt and what happens with documents no label fits. */
export function BehaviorPanel({ ctx }: { ctx: ConfigCtx<Taxonomy> }) {
  const { body, setBody, readOnly } = ctx;
  const taken = useMemo(() => new Set(allPaths(body.labels)), [body.labels]);
  const patch = (p: Partial<Taxonomy>) => setBody((b) => ({ ...b, ...p }));
  const patchUnknown = (p: Partial<UnknownPolicy>) => setBody((b) => ({ ...b, unknown: { ...b.unknown, ...p } }));
  const scope = SCOPES.find((s) => s.value === body.scope);
  const unknown = body.unknown;
  const collides = taken.has(unknown.label.trim().toLowerCase());

  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Card title="Taxonomy" icon={<SlidersHorizontal />} hue="cyan" hint="How the labels are used when a document is classified.">
        <div className="flex flex-col gap-4">
          <Field label="Name" required>
            <Input value={body.name} onChange={(e) => patch({ name: e.target.value })} disabled={readOnly} maxLength={80} invalid={!body.name.trim()} />
          </Field>
          <Field label="Description" hint="For the people who maintain this taxonomy. It is not sent to the model.">
            <TextArea value={body.description} onChange={(e) => patch({ description: e.target.value })} rows={2} disabled={readOnly} maxLength={1000} />
          </Field>
          <Field label="Instructions" hint="Extra guidance added to the prompt of the language model, for example how to break ties or which label to prefer for mixed documents.">
            <TextArea value={body.instructions} onChange={(e) => patch({ instructions: e.target.value })} rows={4} disabled={readOnly} maxLength={4000} />
          </Field>
          <Toggle checked={body.multi_label} onChange={(v) => patch({ multi_label: v })} disabled={readOnly} label="Allow several labels per document"
            hint={body.multi_label ? "Every label that is confident enough is returned, each with its own confidence." : "Exactly one label is chosen: the most likely one."} />
          <div className="flex flex-col gap-1">
            <span className="font-medium">Scope</span>
            <Select value={body.scope} onChange={(v) => patch({ scope: v })} disabled={readOnly} aria-label="Scope" className="w-full" options={SCOPES.map((s) => ({ value: s.value, label: s.label }))} />
            <p className="text-[12px] text-[var(--muted)]">{scope?.text}</p>
          </div>
          <Slider label="Examples per label in the prompt" value={body.few_shot} min={0} max={10} step={1} disabled={readOnly} onChange={(v) => patch({ few_shot: v })}
            format={(v) => (v === 0 ? "none" : String(v))}
            hint={body.few_shot === 0 ? "The model sees descriptions only. Fastest and cheapest, least precise." : "How many of each label's examples the language model sees. More examples improve accuracy and cost more tokens per document."} />
        </div>
      </Card>
      <Card title="When no label fits" icon={<FileQuestion />} hue="amber" hint="What happens with a document whose best label is below the confidence you set.">
        <div className="flex flex-col gap-4">
          <OptionCards label="Policy" value={unknown.mode} onChange={(mode) => patchUnknown({ mode })} disabled={readOnly} columns="grid-cols-1" options={UNKNOWN_MODES} />
          {unknown.mode === "label" && (
            <Field label="Name for documents that fit no label" required error={collides ? "A label of this taxonomy already has this name. Choose another." : null}
              hint="Reserved: no label of this taxonomy can use this name. Default: unknown.">
              <Input value={unknown.label} onChange={(e) => patchUnknown({ label: e.target.value })} disabled={readOnly} maxLength={120} invalid={!unknown.label.trim() || collides} />
            </Field>
          )}
          <Slider label="Minimum confidence" value={unknown.min_confidence} min={0} max={1} step={0.01} disabled={readOnly} onChange={(v) => patchUnknown({ min_confidence: v })} format={(v) => fmtPct(v)}
            hint={`If the best label's confidence is below ${fmtPct(unknown.min_confidence)}, the document is treated as unknown. Raise it to be stricter; documents that miss it follow the policy above.`} />
          {unknown.min_confidence >= 0.95 && <Notice tone="warn">At this level almost every document will count as unknown.</Notice>}
          {unknown.min_confidence === 0 && <Notice tone="info">With 0% every document gets its best label, however unsure the model is.</Notice>}
        </div>
      </Card>
    </div>
  );
}
