// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Box, Braces, Camera, ChevronDown, Database, FlaskConical, Pencil, Play, Sprout, type LucideIcon } from "lucide-react";
import { Badge, Button, EmptyState, IconTile, Menu, Skeleton, StatusDot, Table, Tabs, cx, hueColor, hueLine, type Column } from "@/components/shell";
import { Segmented, StatusBadge, fmtTime, statusOf, useFetch } from "@/components/jobs/ui";
import CodeView from "./CodeView";
import Lineage from "./Lineage";
import { TYPE_HUE, EDIT_DENIED, type Detail, type NodeResult, type Ref, type ResourceType, type RunPreset, type TestRef } from "./types";

type Tab = "overview" | "code" | "lineage" | "data" | "runs";

export const TYPE_LABEL: Record<string, string> = { model: "Model", seed: "Seed", snapshot: "Snapshot", source: "Source", test: "Test", macro: "Macro" };
const TYPE_ICON: Record<ResourceType, LucideIcon> = { model: Box, seed: Sprout, snapshot: Camera, source: Database, test: FlaskConical, macro: Braces };

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-6">
      <h3 className="mb-2 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">{title}</h3>
      {children}
    </section>
  );
}

function RefLinks({ refs, onSelect }: { refs: Ref[]; onSelect: (uid: string) => void }) {
  if (!refs.length) return <span className="text-[var(--muted)]">None</span>;
  return (
    <div className="flex flex-wrap gap-2">
      {refs.map((r) => {
        const hue = TYPE_HUE[r.resource_type as ResourceType];
        return (
          <button key={r.unique_id} type="button" onClick={() => onSelect(r.unique_id)}
            className="inline-flex h-7 cursor-pointer items-center gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-2)] px-2 transition-colors hover:border-[var(--line-strong)] hover:bg-[var(--surface-3)]">
            <span className="size-2 rounded-[3px]" style={{ background: hueColor(hue), boxShadow: `0 0 0 1px ${hueLine(hue)}` }} />
            <span className="text-[12px] text-[var(--muted)]">{TYPE_LABEL[r.resource_type]}</span><span className="mono">{r.name}</span>
          </button>
        );
      })}
    </div>
  );
}

function TestChips({ tests, onSelect }: { tests: TestRef[]; onSelect: (uid: string) => void }) {
  if (!tests.length) return <span className="text-[var(--muted)]">-</span>;
  return (
    <div className="flex flex-wrap gap-1.5">
      {tests.map((t) => (
        <button key={t.unique_id} type="button" onClick={() => onSelect(t.unique_id)} title={t.name}
          className="inline-flex h-5 cursor-pointer items-center gap-1.5 rounded-md border border-[var(--line)] bg-[var(--surface-2)] px-1.5 text-[12px] hover:border-[var(--line-strong)] hover:bg-[var(--surface-3)]">
          <StatusDot tone={t.last_result ? statusOf(t.last_result.status).tone : "neutral"} />
          {t.generic_name ?? t.name}
        </button>
      ))}
    </div>
  );
}

function History({ rows, onOpenRun, outputHidden }: { rows: NodeResult[]; onOpenRun?: (id: number) => void; outputHidden: boolean }) {
  const columns: Column<NodeResult>[] = [
    { key: "status", header: "Status", width: "130px", cell: (r) => <StatusBadge status={r.status} /> },
    { key: "run", header: "Run", width: "80px", cell: (r) => (onOpenRun && r.run_id ? <button type="button" className="text-[var(--link)] hover:underline" onClick={() => onOpenRun(r.run_id!)}>#{r.run_id}</button> : `#${r.run_id}`) },
    { key: "cmd", header: "Command", width: "160px", cell: (r) => <span className="mono">dbt {r.command}</span> },
    { key: "end", header: "Finished", width: "200px", cell: (r) => fmtTime(r.ended_at) },
    { key: "time", header: "Duration", width: "100px", cell: (r) => (r.execution_time != null ? `${r.execution_time.toFixed(2)}s` : "-") },
    { key: "msg", header: "Result", cell: (r) => <span className="text-[var(--muted)]">{r.message ?? (r.failures ? `${r.failures} failing rows` : outputHidden && r.status !== "success" && r.status !== "pass" ? "Error text is shown to people who can run dbt (code.execute)" : "")}</span> },
  ];
  return <Table columns={columns} rows={rows} rowKey={(r, i) => `${r.run_id}:${i}`} empty={<EmptyState compact art="list" title="Not part of a dbt run yet" description="Run this resource to start its history." />} />;
}

function Preview({ uid, refresh }: { uid: string; refresh: number }) {
  const { data, error } = useFetch<{ columns: string[]; rows: unknown[][]; truncated: boolean }>(`/api/dbt/resources/${uid}/preview?limit=50&v=${refresh}`);
  if (error) return <div role="alert" className="m-4 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] p-3">{error}</div>;
  if (!data) return <div role="status" aria-label="Loading data" className="space-y-2 p-4">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-4" style={{ width: `${90 - i * 9}%` }} />)}</div>;
  return (
    <div className="h-full min-h-0 overflow-auto">
      <table className="w-full border-separate border-spacing-0 text-[13px]">
        <thead>
          <tr>{data.columns.map((c) => <th key={c} className="sticky top-0 z-[1] h-[var(--row-h)] whitespace-nowrap border-b border-[var(--line)] bg-[var(--bg)] px-3 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]">{c}</th>)}</tr>
        </thead>
        <tbody>{data.rows.map((r, i) => <tr key={i} className="hover:bg-[var(--hover)]">{r.map((v, j) => <td key={j} className="h-[var(--row-h)] whitespace-nowrap border-b border-[var(--divider)] px-3 tabular-nums">{v == null ? <span className="italic text-[var(--muted)]">null</span> : String(v)}</td>)}</tr>)}</tbody>
      </table>
      {!data.rows.length && <EmptyState compact art="data" title="The table is empty" description="The relation exists but holds no rows." />}
      {data.truncated && <div className="px-3 py-2 text-[12px] text-[var(--muted)]">Showing the first 50 rows</div>}
    </div>
  );
}

function Code({ d, compiling, onCompile }: { d: Detail; compiling: boolean; onCompile?: () => void }) {
  const [compiled, setCompiled] = useState(false);
  const canCompile = d.resource_type === "model" || d.resource_type === "snapshot" || d.resource_type === "test";
  const text = compiled ? d.compiled_code : d.code;
  return (
    <div className="flex h-full min-h-0 flex-col">
      {canCompile && (
        <div className="flex shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3 py-1.5">
          <Segmented label="Code view" value={compiled ? "compiled" : "source"} onChange={(v) => setCompiled(v === "compiled")} options={[{ value: "source", label: "Source" }, { value: "compiled", label: "Compiled" }]} />
          {onCompile && <Button size="sm" className="ml-auto" icon={<FlaskConical />} loading={compiling} onClick={onCompile}>Compile</Button>}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-auto">
        {text ? <CodeView code={text} /> : (
          <EmptyState compact art="data" title="Not compiled yet" description="Compile renders the Jinja in this model into the SQL that dbt runs, without touching the warehouse data."
            action={onCompile ? <Button icon={<FlaskConical />} loading={compiling} onClick={onCompile}>Compile</Button> : undefined} />
        )}
      </div>
    </div>
  );
}

function presetsFor(d: Detail): { label: string; preset: RunPreset }[] {
  const sel = d.resource_type === "source" ? `source:${d.name}` : d.name;
  switch (d.resource_type) {
    case "model": return [
      { label: "Run", preset: { command: "run", select: sel, base: sel } },
      { label: "Build (run and test)", preset: { command: "build", select: sel, base: sel } },
      { label: "Test", preset: { command: "test", select: sel, base: sel } },
    ];
    case "seed": return [
      { label: "Seed", preset: { command: "seed", select: sel, base: sel } },
      { label: "Build", preset: { command: "build", select: sel, base: sel } },
    ];
    case "snapshot": return [
      { label: "Snapshot", preset: { command: "snapshot", select: sel, base: sel } },
      { label: "Build", preset: { command: "build", select: sel, base: sel } },
    ];
    case "source": return [
      { label: "Check freshness", preset: { command: "source freshness", select: sel, base: sel } },
      { label: "Test", preset: { command: "test", select: sel, base: sel } },
    ];
    case "test": return [{ label: "Run test", preset: { command: "test", select: sel, base: sel } }];
    default: return [];
  }
}

function DetailSkeleton() {
  return (
    <div role="status" aria-label="Loading resource" className="space-y-4 p-4">
      <div className="flex items-center gap-3"><Skeleton className="size-8 rounded-lg" /><Skeleton className="h-5 w-56" /></div>
      <Skeleton className="h-3 w-1/3" />
      <Skeleton className="h-24 w-full" />
    </div>
  );
}

export default function ResourceDetail({ uid, docs, refresh = 0, compiling = false, canRun = true, canEdit = false, editDenied, projectName, onSelect, onRun, onCompile, onOpenRun, onEdit }: {
  uid: string; docs: boolean; refresh?: number; compiling?: boolean; canRun?: boolean; canEdit?: boolean; editDenied?: string; projectName?: string; onSelect: (uid: string) => void; onRun: (p: RunPreset) => void;
  onCompile?: (d: Detail) => void; onOpenRun?: (id: number) => void; onEdit?: (path: string) => void;
}) {
  const { data: d, error } = useFetch<Detail>(`/api/dbt/resources/${uid}?v=${refresh}`);
  const [tab, setTab] = useState<Tab>("overview");
  if (error) return <div role="alert" className="m-4 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">{error}</div>;
  if (!d || d.unique_id !== uid) return <DetailSkeleton />;

  const hasData = d.resource_type === "model" || d.resource_type === "seed" || d.resource_type === "snapshot";
  const hasGraph = hasData || d.resource_type === "source";
  const tabs: { value: Tab; label: string }[] = [{ value: "overview", label: "Overview" }, { value: "code", label: "Code" }];
  if (hasGraph) tabs.push({ value: "lineage", label: "Lineage" });
  if (hasData) tabs.push({ value: "data", label: "Data" });
  if (!docs && d.resource_type !== "macro") tabs.push({ value: "runs", label: "Run history" });
  const active = tabs.some((t) => t.value === tab) ? tab : "overview";
  const actions = docs || !canRun ? [] : presetsFor(d);
  const columns = d.columns ?? [];
  const f = d.freshness;
  const dim = "text-[var(--muted)]";
  const Icon = TYPE_ICON[d.resource_type];

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="shrink-0 px-4 pt-3">
        <div className="mb-1 flex flex-wrap items-center gap-2">
          <IconTile icon={<Icon />} hue={TYPE_HUE[d.resource_type]} size="md" />
          <h2 className="mono min-w-0 truncate text-[16px] font-semibold leading-6">{d.name}</h2>
          <Badge>{TYPE_LABEL[d.resource_type]}</Badge>
          {d.materialized && <Badge tone="violet">{d.materialized}</Badge>}
          {d.resource_type === "test" && d.test_type && <Badge>{d.test_type}</Badge>}
          {!docs && d.last_result && <StatusBadge status={d.last_result.status} />}
          {!docs && onEdit && d.path && d.package === projectName && (
            <Button size="sm" className="ml-auto" icon={<Pencil />} disabled={!canEdit} title={canEdit ? `Edit ${d.path}` : editDenied ?? EDIT_DENIED} onClick={() => onEdit(d.path!)}>Edit</Button>
          )}
          {actions.length > 0 && (
            <div className={cx("flex", !(!docs && onEdit && d.path && d.package === projectName) && "ml-auto")}>
              <Button size="sm" variant="primary" icon={<Play />} className="rounded-r-none" onClick={() => onRun(actions[0].preset)}>{actions[0].label}...</Button>
              <Menu align="end" trigger={<button type="button" aria-label="More ways to run" className="ls-primary inline-flex h-6 w-6 cursor-pointer items-center justify-center rounded-r border-l border-white/25"><ChevronDown size={14} /></button>}
                items={actions.map((a) => ({ label: `${a.label}...`, onSelect: () => onRun(a.preset) }))} />
            </div>
          )}
        </div>
        <div className="mono mb-2 truncate text-[12px] text-[var(--muted)]">{d.path}</div>
        <Tabs<Tab> tabs={tabs} value={active} onChange={setTab} />
      </div>
      <div className={cx("min-h-0 flex-1", active === "overview" || active === "runs" ? "overflow-auto" : "overflow-hidden")}>
        {active === "overview" && (
          <div className="px-4 py-4">
            <Section title="Description">
              {d.description ? <p className="max-w-3xl whitespace-pre-wrap leading-5">{d.description}</p> : <p className={dim}>No description. Add one in the YAML file next to this resource.</p>}
            </Section>
            <Section title="Details">
              <dl className="grid max-w-3xl grid-cols-[160px_1fr] gap-y-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
                {d.relation_name && <><dt className={dim}>Relation</dt><dd className="mono">{d.relation_name.replaceAll('"', "")}</dd></>}
                {d.catalog && <><dt className={dim}>Catalog type</dt><dd>{d.catalog.type}</dd></>}
                {d.resource_type === "source" && <><dt className={dim}>Loaded at field</dt><dd className="mono">{d.loaded_at_field ?? "not set"}</dd></>}
                {f && <><dt className={dim}>Freshness</dt><dd>warn after {f.warn_after?.count} {f.warn_after?.period}, error after {f.error_after?.count} {f.error_after?.period}</dd></>}
                {d.resource_type === "test" && d.attached_node && <><dt className={dim}>Applies to</dt><dd><button type="button" className="text-[var(--link)] hover:underline" onClick={() => onSelect(d.attached_node!.unique_id)}>{d.attached_node.name}{d.column_name ? `.${d.column_name}` : ""}</button></dd></>}
                {d.resource_type === "test" && d.severity && <><dt className={dim}>Severity</dt><dd>{d.severity}</dd></>}
                {d.tags.length > 0 && <><dt className={dim}>Tags</dt><dd className="flex flex-wrap gap-1">{d.tags.map((t) => <Badge key={t} tone="cyan">{t}</Badge>)}</dd></>}
                {d.arguments && <><dt className={dim}>Arguments</dt><dd className="mono">{d.arguments.join(", ") || "none"}</dd></>}
                {!docs && d.last_result && <><dt className={dim}>Last result</dt><dd className="flex items-center gap-3"><StatusBadge status={d.last_result.status} /><span className={dim}>run #{d.last_result.run_id}, {fmtTime(d.last_result.ended_at)}</span></dd></>}
              </dl>
            </Section>
            {columns.length > 0 && (
              <Section title={`Columns (${columns.length})`}>
                <Table className="max-w-4xl" rows={columns} rowKey={(c) => c.name} columns={[
                  { key: "name", header: "Name", width: "22%", cell: (c) => <span className="mono">{c.name}</span> },
                  { key: "type", header: "Type", width: "16%", cell: (c) => <span className="mono text-[var(--muted)]">{c.data_type ?? "-"}</span> },
                  { key: "desc", header: "Description", cell: (c) => c.description || <span className={dim}>-</span>, className: "!whitespace-normal" },
                  { key: "tests", header: "Tests", width: "28%", cell: (c) => <TestChips tests={c.tests} onSelect={onSelect} />, className: "!whitespace-normal" },
                ]} />
              </Section>
            )}
            {(d.tests?.length ?? 0) > 0 && <Section title="Tests on the whole resource"><TestChips tests={d.tests!} onSelect={onSelect} /></Section>}
            {d.resource_type !== "macro" && (
              <>
                <Section title={d.resource_type === "test" ? "Checks" : "Depends on"}><RefLinks refs={d.parents ?? []} onSelect={onSelect} /></Section>
                {d.resource_type !== "test" && <Section title="Referenced by"><RefLinks refs={d.children ?? []} onSelect={onSelect} /></Section>}
              </>
            )}
            {(d.depends_on_macros?.length ?? 0) > 0 && <Section title="Macros used"><div className="mono">{d.depends_on_macros!.join(", ")}</div></Section>}
          </div>
        )}
        {active === "code" && (d.code ? <Code d={d} compiling={compiling} onCompile={!docs && canRun && onCompile ? () => onCompile(d) : undefined} /> : <EmptyState compact art="data" title="No SQL to show" description={`Sources and seeds have no SQL. Seeds are loaded from ${d.path}.`} />)}
        {active === "lineage" && <Lineage key={uid} uid={uid} onSelect={onSelect} />}
        {active === "data" && <Preview uid={uid} refresh={refresh} />}
        {active === "runs" && <History rows={d.history} onOpenRun={onOpenRun} outputHidden={!canRun} />}
      </div>
    </div>
  );
}
