// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { ArrowRight, Eye, ListChecks, Shuffle } from "lucide-react";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconTile, Select, Skeleton, toast } from "@/components/shell";
import { useEnvironment } from "@/components/env/envStore";
import type { ApplyResponse, KindInfo, PreviewResponse } from "@/components/env/types";
import { CheckCard } from "./CheckCard";
import { Panel } from "./Panel";
import { ApplyPanel, type ApplyDraft } from "./ApplyPanel";
import { EMPTY_MAPPING, MappingEditor, mappingCount, toMapping, type MappingDraft } from "./MappingEditor";
import { itemKey, PreviewPanel } from "./PreviewPanel";
import { countsText } from "./promotionUi";
import { ResultTable } from "./ResultTable";
import { useSave } from "./useSave";

type Previewed = { key: string; data: PreviewResponse };

/** Promote tab: choose source, target and kinds, preview the differences, then apply or dry-run them. */
export function PromoteForm({ onHistory }: { onHistory: () => void }) {
  const { items, currentSlug } = useEnvironment();
  const kindsQ = useFetch<{ items: KindInfo[] }>("/api/environments/promotions/kinds");
  const [source, setSource] = useState(currentSlug ?? items[0]?.slug ?? "");
  const [target, setTarget] = useState(() => items.find((e) => e.slug !== (currentSlug ?? items[0]?.slug))?.slug ?? "");
  const [kinds, setKinds] = useState<string[]>([]);
  const [mapping, setMapping] = useState<MappingDraft>(EMPTY_MAPPING);
  const [showMapping, setShowMapping] = useState(false);
  const [preview, setPreview] = useState<Previewed | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [apply, setApply] = useState<ApplyDraft>({ dryRun: true, note: "", confirm: "" });
  const [result, setResult] = useState<ApplyResponse | null>(null);
  const previewing = useSave();
  const applying = useSave();

  const inputsKey = JSON.stringify([source, target, kinds, toMapping(mapping)]);
  const fresh = preview && preview.key === inputsKey ? preview.data : null;
  const targetEnv = items.find((e) => e.slug === target);
  const targetName = targetEnv?.name ?? target;
  const options = items.map((e) => ({ value: e.slug, label: e.name }));
  const kindList = kindsQ.data?.items ?? [];
  const ready = source !== "" && target !== "" && source !== target && kinds.length > 0;

  function runPreview() {
    void previewing.run(async () => {
      const data = await api<PreviewResponse>("/api/environments/promotions/preview", { method: "POST", body: JSON.stringify({ source, target, kinds, mapping: toMapping(mapping) }) });
      setPreview({ key: inputsKey, data });
      setSelected(data.items.filter((i) => i.status !== "unchanged").map(itemKey));
      setResult(null);
      setApply((a) => ({ ...a, confirm: "" }));
    });
  }

  function runApply() {
    if (!fresh) return;
    void applying.run(async () => {
      const chosen = fresh.items.filter((i) => selected.includes(itemKey(i))).map((i) => ({ kind: i.kind, name: i.name }));
      const res = await api<ApplyResponse>("/api/environments/promotions", {
        method: "POST",
        body: JSON.stringify({ source, target, kinds, selected: chosen, mapping: toMapping(mapping), dry_run: apply.dryRun, confirm: apply.confirm || null, note: apply.note }),
      });
      setResult(res);
      if (!apply.dryRun) setPreview(null);
      const description = countsText(res.counts);
      if (res.status === "dry_run") toast.info("Dry run finished", { description });
      else if (res.status === "applied") toast.success(`Promoted to ${targetName}`, { description });
      else if (res.status === "partial") toast.warning(`Partly promoted to ${targetName}`, { description });
      else toast.error(`Promotion to ${targetName} failed`, { description });
    });
  }

  if (kindsQ.error) return <ErrorBanner>{kindsQ.error}</ErrorBanner>;
  if (!kindsQ.data) return <div role="status" aria-label="Loading" className="flex flex-col gap-3"><Skeleton className="h-24 w-full" /><Skeleton className="h-40 w-full" /></div>;
  if (items.length < 2) return <EmptyState art="folder" title="Promotion needs two environments" description="Promotion copies assets between two environments. Create a second environment first." />;

  return (
    <div className="max-w-[960px] space-y-4">
      <Panel title="Route" description="Assets are copied from the source into the target." icon={<ArrowRight />} hue="violet">
        <div className="flex flex-wrap items-end gap-4">
          <div className="flex flex-col gap-1.5"><span className="font-medium">From</span><Select aria-label="Source environment" className="w-[240px]" value={source} onChange={setSource} options={options} /></div>
          <IconTile icon={<ArrowRight />} hue="violet" size="md" className="mb-0.5" />
          <div className="flex flex-col gap-1.5"><span className="font-medium">To</span><Select aria-label="Target environment" className="w-[240px]" value={target} onChange={setTarget} options={options} /></div>
        </div>
        {source === target && <p role="alert" className="mt-3 text-[13px] text-[var(--err)]">Source and target must be different environments.</p>}
      </Panel>

      <Panel title="What to promote" description="Pick the kinds of assets to compare." icon={<ListChecks />} hue="blue"
        action={<Button size="sm" onClick={() => setKinds(kinds.length === kindList.length ? [] : kindList.map((k) => k.id))}>{kinds.length === kindList.length ? "Clear all" : "Select all"}</Button>}>
        <div className="grid grid-cols-2 gap-2">
          {kindList.map((k) => (
            <CheckCard key={k.id} label={k.label} description={k.description} checked={kinds.includes(k.id)}
              onChange={(v) => setKinds(v ? [...kinds, k.id] : kinds.filter((x) => x !== k.id))} />
          ))}
        </div>
      </Panel>

      <Panel title="Mapping" description="Optional: rename engines, warehouses, catalogs and schemas, or replace text, while copying." icon={<Shuffle />} hue="cyan"
        action={<Button size="sm" onClick={() => setShowMapping(!showMapping)} aria-expanded={showMapping}>{showMapping ? "Hide mapping" : "Mapping"}{mappingCount(mapping) > 0 ? ` (${mappingCount(mapping)})` : ""}</Button>}
        collapsed={!showMapping}>
        <MappingEditor value={mapping} onChange={setMapping} />
      </Panel>

      <div className="flex items-center gap-3">
        <Button variant="primary" icon={<Eye />} disabled={!ready || previewing.busy} loading={previewing.busy} onClick={runPreview}>{previewing.busy ? "Comparing" : "Preview"}</Button>
        {preview && !fresh && <Badge tone="warn" dot>The choices changed. Preview again to refresh the comparison.</Badge>}
      </div>

      {fresh && (
        <div className="space-y-4">
          <PreviewPanel preview={fresh} kinds={kindList} selected={selected} onSelected={setSelected} targetName={targetName} />
          <ApplyPanel draft={apply} onDraft={setApply} rules={fresh.target_rules} targetName={targetName} selectedCount={selected.length}
            busy={applying.busy} onApply={runApply} />
        </div>
      )}
      {result && <ResultTable result={result} kinds={kindList} onHistory={onHistory} />}
    </div>
  );
}
