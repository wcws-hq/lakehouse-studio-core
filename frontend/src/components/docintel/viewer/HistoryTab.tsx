// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, type ReactNode } from "react";
import { Clock, ScanLine, Timer } from "lucide-react";
import { Badge, Button, EmptyState } from "@/components/shell";
import type { VizSpec } from "@/components/charts";
import { ChartCard } from "../ChartCard";
import { Card, CopyId, JsonBlock, KeyValueList, Notice, StatusChip, fmtCost, fmtMs, fmtNum, fmtPct, whenShort } from "../ui";
import type { ResolvedRef, RunRecord } from "../types";
import { useViewer } from "./context";
import { RUN_KIND_LABEL, isDryRun, refLabel } from "./model";

const DOT: Record<string, string> = { succeeded: "var(--ok)", needs_review: "var(--warn)", failed: "var(--err)", cancelled: "var(--faint)", queued: "var(--faint)", running: "var(--info)" };

function Ref({ r }: { r: ResolvedRef | null }) {
  if (!r) return null;
  return <span className="inline-flex flex-wrap items-center gap-x-2">{refLabel(r)}<CopyId value={r.content_hash} label="content hash" short={10} /></span>;
}

/** One run as a card of a timeline: what ran, with which versions, at what cost, and whether it came from the cache. */
function RunEntry({ run, shown, onOpen }: { run: RunRecord; shown: boolean; onOpen: (id: string) => void }) {
  const v = run.versions;
  const u = run.usage;
  const hasResults = (run.status === "succeeded" || run.status === "needs_review") && run.kind !== "parse";
  const rows: [ReactNode, ReactNode][] = [];
  if (v.parser) rows.push(["Parser", `${v.parser}${v.parser_version ? ` ${v.parser_version}` : ""}${v.ocr_engine ? `, OCR ${v.ocr_engine}` : ""}`]);
  if (v.schema_ref) rows.push(["Schema", <Ref key="s" r={v.schema_ref} />]);
  if (v.taxonomy_ref) rows.push(["Taxonomy", <Ref key="t" r={v.taxonomy_ref} />]);
  if (v.policy_ref) rows.push(["Policy", <Ref key="p" r={v.policy_ref} />]);
  if (v.models.length > 0 || v.model) rows.push(["Model", v.models.length > 0 ? v.models.join(", ") : v.model]);
  if (run.kind === "process" || v.model) rows.push(["Prompt template", `${v.prompt_template_version}${v.local_classifier_version != null ? `, local classifier v${v.local_classifier_version}` : ""}`]);
  rows.push(["Usage", `${fmtNum(u.pages)} ${u.pages === 1 ? "page" : "pages"}, ${fmtNum(u.tokens_in)} tokens in, ${fmtNum(u.tokens_out)} out, ${fmtNum(u.model_calls)} model ${u.model_calls === 1 ? "call" : "calls"}`]);
  rows.push(["Time", `${fmtMs(u.total_ms)} in total (parse ${fmtMs(u.parse_ms)}, model ${fmtMs(u.llm_ms)}), cost ${fmtCost(u.cost_usd)}`]);
  const cache = Object.entries(run.cache);
  if (cache.length > 0 || u.cache_hits > 0) rows.push(["Cache", [...cache.map(([k, hit]) => `${k} ${hit ? "reused" : "computed"}`), u.cache_hits > 0 ? `${u.cache_hits} ${u.cache_hits === 1 ? "hit" : "hits"}` : null].filter(Boolean).join(", ")]);
  if (v.settings_hash) rows.push(["Settings hash", <CopyId key="h" value={v.settings_hash} label="settings hash" short={12} />]);
  rows.push(["Run ID", <CopyId key="r" value={run.id} label="run ID" />]);

  return (
    <li className="relative pl-6">
      <span aria-hidden className="absolute left-[-6px] top-4 size-3 rounded-full border-2 border-[var(--bg)]" style={{ background: DOT[run.status] ?? "var(--faint)" }} />
      <article aria-label={`${RUN_KIND_LABEL[run.kind]} run`} className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <span className="text-[13px] font-semibold">{RUN_KIND_LABEL[run.kind]}</span>
          <StatusChip status={run.status} />
          {isDryRun(run) && <Badge tone="warn">Dry run</Badge>}
          {shown && <Badge tone="info" dot>Shown</Badge>}
          <span className="ml-auto text-[12px] text-[var(--muted)]" title={run.created_at}>{whenShort(run.created_at)}{run.created_by ? ` by ${run.created_by}` : ""}</span>
        </div>
        {run.error && <Notice tone="err" className="mb-2"><span className="font-medium">{run.error.code ?? "error"}</span>{run.error.message ? `: ${run.error.message}` : ""}</Notice>}
        <KeyValueList rows={rows} />
        {hasResults && !shown && <div className="mt-2.5"><Button size="sm" onClick={() => onOpen(run.id)}>Show these results</Button></div>}
      </article>
    </li>
  );
}

/** How this document was read and everything that was run on it: the parser and its libraries, where the time went, and every run with the exact versions behind it. */
export function HistoryTab() {
  const { parsed, runs, run, openRun, openReparse, record } = useViewer();
  const p = parsed.provenance;
  const timing = useMemo<VizSpec | null>(() => {
    const entries = Object.entries(p.timings_ms).filter(([, ms]) => ms > 0).sort((a, b) => b[1] - a[1]);
    if (entries.length === 0) return null;
    entries.reverse();
    return { type: "cartesian", horizontal: true, stack: "none", legend: "hidden", labels: true, categories: entries.map(([k]) => k.replace(/_/g, " ")), y: { title: "Time", min: 0, format: fmtMs }, series: [{ name: "Time", kind: "bar", values: entries.map(([, ms]) => ms), format: fmtMs }] };
  }, [p.timings_ms]);
  const libraries = Object.entries(p.libraries);
  const s = parsed.stats;

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-auto p-3">
      <Card title="Parse" hint={record.parse_hash ? `Cache key ${record.parse_hash.slice(0, 12)}` : undefined}
        actions={openReparse ? <Button size="sm" icon={<ScanLine />} onClick={openReparse}>Re-parse</Button> : undefined}>
        <KeyValueList rows={[
          ["Parser", `${p.parser} ${p.parser_version}`],
          ["OCR engine", p.ocr_engine ? `${p.ocr_engine}${p.ocr_engine_version ? ` ${p.ocr_engine_version}` : ""}` : "Not used"],
          ["Strategy", p.strategy ?? "-"],
          ["Parsed", p.started_at ? whenShort(p.started_at) : "-"],
          ["Language", parsed.languages.length > 0 ? parsed.languages.map((l) => `${l.code} ${fmtPct(l.confidence)}`).join(", ") : (parsed.language ?? "-")],
          ["Content", `${fmtNum(parsed.page_count)} pages, ${fmtNum(s.words)} words, ${fmtNum(s.blocks)} blocks, ${fmtNum(s.tables)} tables, ${fmtNum(s.figures)} figures`],
          ["OCR pages", fmtNum(s.ocr_pages)],
          ["Text confidence", fmtPct(s.mean_confidence)],
        ]} />
        {libraries.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-1.5" aria-label="Libraries">
            {libraries.map(([name, version]) => <Badge key={name}>{name} {version}</Badge>)}
          </div>
        )}
        {Object.keys(p.options).length > 0 && (
          <details className="mt-3">
            <summary className="cursor-pointer text-[13px] text-[var(--muted)]">Options of this parse</summary>
            <JsonBlock value={p.options} maxHeight={200} className="mt-1.5" />
          </details>
        )}
        {p.warnings.length > 0 && (
          <Notice tone="warn" className="mt-3"><ul className="m-0 list-disc pl-4">{p.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul></Notice>
        )}
      </Card>

      <ChartCard title="Where the time went" hint="Parse stages, in milliseconds" icon={<Timer />} hue="amber" spec={timing} empty="The parser recorded no timings (the parse came from the cache)." height={Math.max(140, Object.keys(p.timings_ms).length * 34 + 60)} />

      <section aria-label="Runs">
        <h3 className="mb-2 flex items-center gap-2 text-[14px] font-semibold"><Clock size={14} aria-hidden />Runs on this document <span className="font-normal text-[var(--muted)]">{runs.length}</span></h3>
        {runs.length === 0 ? (
          <EmptyState compact art="list" title="Nothing was run yet" description="Runs appear here with the exact versions and cost behind every result." />
        ) : (
          <ol className="m-0 ml-1.5 flex list-none flex-col gap-3 border-l border-[var(--line)] p-0">
            {runs.map((r) => <RunEntry key={r.id} run={r} shown={r.id === run?.id} onOpen={openRun} />)}
          </ol>
        )}
      </section>
    </div>
  );
}
