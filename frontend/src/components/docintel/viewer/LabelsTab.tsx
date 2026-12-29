// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { ChevronRight, Tags } from "lucide-react";
import { Badge, Button, Input, Select, toast } from "@/components/shell";
import { send } from "../api";
import { Card, ConfidenceBar, KeyValueList, JsonBlock, Notice, cx, fmtPct, leafLabel } from "../ui";
import type { ClassificationResult, ConfigVersion, LabelScore, LabelSpec, Taxonomy } from "../types";
import { useViewer } from "./context";
import { useResource } from "./data";
import { CitationList } from "./Evidence";
import { ResultGate } from "./ResultGate";
import { formatValue } from "./model";

const TOP_SCORES = 10;

/** Every label of a taxonomy as its full path ("finance/invoice"), the way results name them. Leaves only when `leaves`. */
function flatten(labels: LabelSpec[], prefix: string[], leaves: boolean): { path: string; description: string }[] {
  const out: { path: string; description: string }[] = [];
  for (const l of labels) {
    const parts = [...prefix, l.name];
    if (l.children.length === 0 || !leaves) out.push({ path: parts.join("/"), description: l.description });
    out.push(...flatten(l.children, parts, leaves));
  }
  return out;
}

function LabelPath({ label }: { label: LabelScore }) {
  const parts = label.path.length > 0 ? label.path : label.label.split("/");
  return (
    <span className="flex flex-wrap items-center gap-1">
      {parts.map((p, i) => (
        <span key={i} className="inline-flex items-center gap-1">
          {i > 0 && <ChevronRight size={12} className="text-[var(--faint)]" aria-hidden />}
          <span className={cx("text-[13px]", i === parts.length - 1 ? "font-semibold" : "text-[var(--muted)]")}>{p}</span>
          {label.level_confidences[i] != null && <span className="text-[11px] tabular-nums text-[var(--faint)]" title={`Confidence at level ${i + 1}`}>{fmtPct(label.level_confidences[i])}</span>}
        </span>
      ))}
    </span>
  );
}

/** Per page or per field results of a classification that was run with that scope. */
function ScopedResults({ cls }: { cls: ClassificationResult }) {
  const { parsed } = useViewer();
  const rows: [string, ClassificationResult][] = cls.pages
    ? cls.pages.map((p, i): [string, ClassificationResult] => [`Page ${parsed.pages[i]?.number ?? i + 1}`, p])
    : Object.entries(cls.fields ?? {}).map(([name, c]): [string, ClassificationResult] => [name, c]);
  if (rows.length === 0) return null;
  return (
    <Card title={cls.pages ? "Per page" : "Per field"} hint="Labels of each part when the taxonomy classifies parts of the document">
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {rows.map(([name, c]) => (
          <li key={name} className="flex items-center gap-3">
            <span className="w-24 shrink-0 truncate text-[13px] text-[var(--muted)]" title={name}>{name}</span>
            <span className="min-w-0 flex-1 truncate text-[13px]">{c.unknown || !c.labels[0] ? <span className="text-[var(--faint)]">Unknown</span> : c.labels[0].label}</span>
            {c.labels[0] && !c.unknown && <ConfidenceBar value={c.labels[0].confidence} compact />}
          </li>
        ))}
      </ul>
    </Card>
  );
}

/** Choose the right label and record it: it becomes a training example for the classifier and an evaluation example. */
function CorrectLabel({ cls, taxonomy, runId, taxonomyId }: { cls: ClassificationResult; taxonomy: Taxonomy; runId: string; taxonomyId: string }) {
  const { documentId, reloadRun } = useViewer();
  const options = useMemo(() => flatten(taxonomy.labels, [], true), [taxonomy]);
  const current = cls.unknown ? [] : cls.labels.map((l) => l.label);
  const [chosen, setChosen] = useState<string[]>(current);
  const [comment, setComment] = useState("");
  const [saving, setSaving] = useState(false);
  const [recorded, setRecorded] = useState<string[] | null>(null);
  const changed = chosen.length > 0 && [...chosen].sort().join("|") !== [...current].sort().join("|");

  const save = async () => {
    setSaving(true);
    try {
      await send("POST", `/api/docintel/documents/${encodeURIComponent(documentId)}/corrections`, { run_id: runId, labels: chosen, taxonomy_id: taxonomyId, comment });
      toast.success(chosen.length === 1 ? `Recorded the label ${chosen[0]}` : `Recorded ${chosen.length} labels`);
      setRecorded(chosen);
      setComment("");
      reloadRun();
    } catch {
      // the failure was shown as a toast
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card title="Correct the label" hint="Your choice trains the classifier and joins the evaluation data" icon={<Tags />} hue="violet">
      {recorded && <Notice tone="info" className="mb-3">Recorded: {recorded.join(", ")}. It is used for training; this result stays as the model produced it.</Notice>}
      <div className="flex flex-col gap-3">
        {taxonomy.multi_label ? (
          <fieldset className="m-0 flex max-h-56 flex-col gap-1.5 overflow-auto border-0 p-0">
            <legend className="mb-1 text-[12px] text-[var(--muted)]">Choose every label that applies</legend>
            {options.map((o) => (
              <label key={o.path} className="flex cursor-pointer items-start gap-2 text-[13px]">
                <input type="checkbox" className="mt-0.5 accent-[var(--accent)]" checked={chosen.includes(o.path)} onChange={(e) => setChosen((c) => (e.target.checked ? [...c, o.path] : c.filter((x) => x !== o.path)))} />
                <span><span className="font-medium">{o.path}</span>{o.description && <span className="block text-[12px] text-[var(--muted)]">{o.description}</span>}</span>
              </label>
            ))}
          </fieldset>
        ) : (
          <Select<string> aria-label="Correct label" value={chosen[0] ?? null} placeholder="Choose the label" onChange={(v) => setChosen([v])} className="w-full"
            options={options.map((o) => ({ value: o.path, label: o.path, description: o.description || undefined }))} />
        )}
        <Input aria-label="Comment" value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Comment (optional)" maxLength={2000} wrapperClassName="w-full" />
        <div className="flex justify-end"><Button variant="primary" loading={saving} disabled={!changed} onClick={() => void save()}>Record correction</Button></div>
      </div>
    </Card>
  );
}

function LabelsBody({ cls }: { cls: ClassificationResult }) {
  const { run, canCorrectLabels, selectBox } = useViewer();
  const ref = cls.taxonomy_ref ?? run?.versions.taxonomy_ref ?? null;
  const taxonomy = useResource<ConfigVersion>(ref ? `/api/docintel/taxonomies/${encodeURIComponent(ref.id)}/versions/${encodeURIComponent(ref.version)}` : null);
  const [all, setAll] = useState(false);
  const scores = useMemo(() => Object.entries(cls.scores).sort((a, b) => b[1] - a[1]), [cls.scores]);
  const chosen = new Set(cls.labels.map((l) => l.label));
  const shown = all ? scores : scores.slice(0, TOP_SCORES);
  const details = Object.entries(cls.engine_details ?? {});
  const scalar = details.filter(([, v]) => typeof v !== "object" || v === null);
  const nested = details.filter(([, v]) => typeof v === "object" && v !== null);

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-auto p-3">
      {cls.unknown && <Notice tone="warn">No label was confident enough, so the document is marked unknown.</Notice>}
      {cls.needs_review && <Notice tone="warn">This classification is flagged for review.</Notice>}
      <Card title={cls.unknown ? "Best guesses" : cls.labels.length === 1 ? "Label" : "Labels"} hint={ref ? `${ref.name}@${ref.version}` : undefined}>
        {cls.labels.length === 0 ? (
          <p className="text-[13px] text-[var(--muted)]">The classifier returned no label.</p>
        ) : (
          <ul className="m-0 flex list-none flex-col gap-3 p-0">
            {cls.labels.map((l) => (
              <li key={l.label} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
                <LabelPath label={l} />
                <ConfidenceBar value={l.confidence} label={`Confidence of ${l.label}`} />
              </li>
            ))}
          </ul>
        )}
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          <Badge tone="info">Engine: {cls.engine}</Badge>
          {cls.model && <Badge>{cls.model}</Badge>}
          <Badge>Scope: {cls.scope}</Badge>
        </div>
      </Card>

      {scores.length > 0 && (
        <Card title="Scores" hint="How strongly each label matched, highest first">
          <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
            {shown.map(([label, score]) => (
              <li key={label} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_auto] items-center gap-3 text-[13px]">
                <span className={cx("truncate", chosen.has(label) && "font-semibold")} title={label}>{leafLabel(label)}</span>
                <span className="h-2 overflow-hidden rounded-full bg-[var(--surface-4)]" role="meter" aria-label={`Score of ${label}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(score * 100)}>
                  <span className="block h-full rounded-full" style={{ width: `${Math.max(1, score * 100)}%`, background: chosen.has(label) ? "var(--accent)" : "var(--muted)" }} />
                </span>
                <span className="w-10 text-right tabular-nums text-[12px] text-[var(--muted)]">{fmtPct(score)}</span>
              </li>
            ))}
          </ul>
          {scores.length > TOP_SCORES && <Button size="sm" variant="ghost" className="mt-2" onClick={() => setAll((v) => !v)}>{all ? "Show fewer" : `Show all ${scores.length}`}</Button>}
        </Card>
      )}

      {cls.rationale && (
        <Card title="Why this label" hint="The reasoning the classifier gave">
          <p className="m-0 whitespace-pre-wrap break-words text-[13px] leading-5">{cls.rationale}</p>
        </Card>
      )}

      {cls.citations.length > 0 && (
        <Card title="Evidence" hint="Text of the document the label is based on">
          <CitationList citations={cls.citations} onShow={(i) => selectBox(`l:${i}`)} />
        </Card>
      )}

      <ScopedResults cls={cls} />

      {details.length > 0 && (
        <Card title="Engine details" hint="Which engine decided and what it considered">
          {scalar.length > 0 && <KeyValueList rows={scalar.map(([k, v]) => [k.replace(/_/g, " "), formatValue(v)])} />}
          {nested.map(([k, v]) => (
            <details key={k} className={scalar.length > 0 ? "mt-3" : undefined}>
              <summary className="cursor-pointer text-[13px] text-[var(--muted)]">{k.replace(/_/g, " ")}</summary>
              <JsonBlock value={v} maxHeight={220} className="mt-1.5" />
            </details>
          ))}
        </Card>
      )}

      {canCorrectLabels && run && ref && taxonomy.data?.body && <CorrectLabel key={run.id} cls={cls} taxonomy={taxonomy.data.body as Taxonomy} runId={run.id} taxonomyId={ref.id} />}
    </div>
  );
}

/** The classification of the run: the chosen labels and their confidence per level, every label's score, the engine that decided, the rationale and evidence, and a control to correct the label. */
export function LabelsTab() {
  const { run } = useViewer();
  return (
    <ResultGate what="classification" present={!!run?.classification} hint="This run did not classify the document: the project has no taxonomy, or classification was skipped. Choose a taxonomy when you re-run.">
      {run?.classification && <LabelsBody cls={run.classification} />}
    </ResultGate>
  );
}
