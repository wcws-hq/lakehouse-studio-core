// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Undo2 } from "lucide-react";
import { Badge, Button, Select, Skeleton } from "@/components/shell";
import { useFetch } from "../api";
import { projectHref } from "../ProjectShell";
import { ConfidenceBar, Notice } from "../ui";
import type { ConfigRecord, ConfigRef, ConfigVersion, Taxonomy } from "../types";
import { leafPaths } from "./fields";

/** The body of a taxonomy (the version the run used, or the newest one of the project default). */
function useTaxonomy(ref: ConfigRef | null): { taxonomy: Taxonomy | null; loading: boolean; error: string | null } {
  const id = ref ? encodeURIComponent(ref.id) : null;
  const record = useFetch<ConfigRecord>(id && !ref?.version ? `/api/docintel/taxonomies/${id}` : null);
  const version = ref?.version ?? (record.data?.id === ref?.id ? record.data?.latest?.version : undefined) ?? null;
  const body = useFetch<ConfigVersion>(id && version ? `/api/docintel/taxonomies/${id}/versions/${encodeURIComponent(version)}` : null);
  const ready = !!ref && body.data?.version === version && body.data.body !== null;
  return {
    taxonomy: ready ? (body.data?.body as unknown as Taxonomy) : null,
    loading: !!ref && !ready && !record.error && !body.error,
    error: ref ? record.error ?? body.error : null,
  };
}

/**
 * Label correction: the proposed label with its confidence, and a choice among the leaf labels of the taxonomy (several when the taxonomy allows
 * more than one label per document). `value` is the corrected label set or null while the proposal stands.
 */
export function LabelPanel({ projectId, taxonomyRef, proposed, value, readOnly, onChange }: {
  projectId: string; taxonomyRef: ConfigRef | null; proposed: { label: string; confidence: number | null }[]; value: string[] | null; readOnly: boolean; onChange: (labels: string[] | null) => void;
}) {
  const { taxonomy, loading, error } = useTaxonomy(taxonomyRef);
  const current = value ?? proposed.map((p) => p.label);
  const found = taxonomy ? leafPaths(taxonomy.labels) : [];
  const leaves = [...current.filter((c) => !found.includes(c)), ...found];

  return (
    <div className="flex flex-col gap-2.5" data-label-control>
      <div className="flex flex-wrap items-center gap-2">
        {proposed.length === 0 ? <span className="text-[var(--muted)]">No label was proposed.</span> : proposed.map((p) => (
          <span key={p.label} className="inline-flex items-center gap-2"><Badge tone="violet">{p.label}</Badge><ConfidenceBar value={p.confidence} compact label={`Confidence of ${p.label}`} /></span>
        ))}
        {value && <Badge tone="info">Edited</Badge>}
        {taxonomyRef && <Link href={projectHref(projectId, "taxonomies", taxonomyRef.id)} className="ml-auto text-[12px] text-[var(--link)] hover:underline">Open taxonomy</Link>}
      </div>
      {!taxonomyRef && <Notice tone="info">This run used no taxonomy, so there are no labels to choose from. Add a taxonomy to the project to classify documents.</Notice>}
      {taxonomyRef && loading && <Skeleton className="h-8 w-full" />}
      {taxonomyRef && error && <Notice tone="warn">The taxonomy could not be loaded: {error}</Notice>}
      {taxonomy && !readOnly && (taxonomy.multi_label ? (
        <div role="group" aria-label="Labels" className="max-h-[200px] overflow-auto rounded border border-[var(--control-border)] bg-[var(--surface-1)] p-1">
          {leaves.map((l) => (
            <label key={l} className="flex min-h-8 cursor-pointer items-center gap-2 rounded px-2 hover:bg-[var(--hover)]">
              <input type="checkbox" checked={current.includes(l)} className="size-4 accent-[var(--accent)]"
                onChange={() => onChange(current.includes(l) ? current.filter((c) => c !== l) : [...current, l])} />
              <span className="min-w-0 flex-1 truncate">{l}</span>
            </label>
          ))}
        </div>
      ) : (
        <Select value={current[0] ?? null} onChange={(l) => onChange([l])} aria-label="Correct label" placeholder="Choose a label" className="w-full"
          options={leaves.map((l) => ({ value: l, label: l }))} />
      ))}
      {value && !readOnly && <Button size="sm" icon={<Undo2 />} className="self-start" onClick={() => onChange(null)}>Restore proposed label</Button>}
    </div>
  );
}
