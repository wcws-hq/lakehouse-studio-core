// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowDown, ArrowUp, Bot, ChevronDown, FlaskConical, MoreVertical, Plus, Sparkles } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { Badge, Button, EmptyState, IconButton, IconTile, Menu, Page, PageHeader, SearchInput, Skeleton, Tabs, toast } from "@/components/shell";
import { Banner, ButtonGroup, CheckToggle, ColumnChooser, ConfirmDialog, linkCls, useFetch, useTrainBlock } from "@/components/ml/ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { ExperimentBanner } from "./ExperimentBanner";
import { CreateExperimentDialog, RenameExperimentDialog } from "./ExperimentDialogs";
import { TrainDialog } from "./TrainDialog";
import { ErrorState, TYPE_HUE } from "./parts";
import { ResizeHandle, useColumnWidths } from "./resize";
import { useRecentExperiments, useStored } from "./storage";
import { EXPERIMENT_TYPE_LABEL, enc, type Experiment, type ExperimentType, type ServerStatus } from "./types";

type Tab = "all" | ExperimentType;
type Scope = "recent" | "mine" | "all";
type SortKey = "name" | "type" | "description" | "created_by" | "last_modified" | "runs" | "created";
type Col = { id: SortKey | "id" | "location"; label: string; width: number; sort?: SortKey; cell: (e: Experiment) => React.ReactNode };

const RECENT_WINDOW_MS = 30 * 86_400_000;
const PAGE_SIZE = 25;
const DEFAULT_COLUMNS = ["name", "type", "description", "created_by", "last_modified"];
const TABS = [{ value: "all" as Tab, label: "All" }, { value: "agents" as Tab, label: "Agents" }, { value: "machine_learning" as Tab, label: "Machine learning" }];

const ago = (ms: number | null) => <span title={formatDate(ms)}>{timeAgo(ms) || "-"}</span>;

export function ExperimentsList() {
  const router = useRouter();
  const canChange = useCanChange(); // creating, renaming, deleting and sharing an experiment are refused (403) to a read-only role
  const params = useSearchParams();
  const [text, setText] = useState("");
  const [search, setSearch] = useState("");
  const [tab, setTab] = useState<Tab>("all");
  const [scope, setScope] = useState<Scope>("recent");
  const [deleted, setDeleted] = useState(false);
  const [sort, setSort] = useState<{ key: SortKey; dir: "ASC" | "DESC" }>({ key: "last_modified", dir: "DESC" });
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [train, setTrain] = useState(false);
  const trainBlock = useTrainBlock(); // training starts a process on the server: refused (403) without code.execute, and to a read-only role
  const [picked, setCreate] = useState<ExperimentType | null>(null);
  const [rename, setRename] = useState<Experiment | null>(null);
  const [remove, setRemove] = useState<Experiment[] | null>(null);
  const [permissions, setPermissions] = useState<Experiment | null>(null);
  const [chosen, setChosen] = useStored<string[]>("ml.experiments.list.columns");
  const visibleIds = chosen ?? DEFAULT_COLUMNS;
  const recent = useRecentExperiments();

  // The New menu opens this page with ?create=1[&type=agents].
  const urlType: ExperimentType | null = params.get("create") === "1" ? (params.get("type") === "agents" ? "agents" : "machine_learning") : null;
  const create = picked ?? urlType;
  const closeCreate = () => { setCreate(null); if (urlType) router.replace("/experiments"); };
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    const t = setTimeout(() => setSearch(text.trim()), 250);
    return () => clearTimeout(t);
  }, [text]);

  const server = useFetch<ServerStatus>("/api/experiments/server");
  const query = new URLSearchParams({ view: deleted ? "deleted" : "active" });
  if (search) query.set("search", search);
  const list = useFetch<{ items: Experiment[] }>(`/api/experiments?${query}`, 10000);

  const columns: Col[] = useMemo(() => [
    { id: "name", label: "Name", width: 294, sort: "name", cell: (e) => (
      <span className="flex min-w-0 items-center gap-2.5">
        <IconTile icon={e.type === "agents" ? <Bot /> : <FlaskConical />} hue={TYPE_HUE[e.type] ?? "cyan"} size="xs" className="shrink-0" />
        {e.lifecycle_stage === "deleted"
          ? <span className="truncate text-[var(--muted)]" title={e.name}>{e.name}</span>
          : <Link href={`/experiments/${e.experiment_id}`} className={`${linkCls} truncate font-medium`} title={e.name}>{e.name}</Link>}
      </span>) },
    { id: "type", label: "Type", width: 180, sort: "type", cell: (e) => <Badge tone={e.type === "agents" ? "violet" : "cyan"}>{EXPERIMENT_TYPE_LABEL[e.type]}</Badge> },
    { id: "description", label: "Description", width: 294, sort: "description", cell: (e) => e.description || <span className="text-[var(--muted)]">-</span> },
    { id: "created_by", label: "Created by", width: 200, sort: "created_by", cell: (e) => e.created_by ?? "-" },
    { id: "last_modified", label: "Last modified", width: 200, sort: "last_modified", cell: (e) => ago(e.last_update_time) },
    { id: "runs", label: "Runs", width: 90, sort: "runs", cell: (e) => <span className="tnum">{e.run_count ?? "-"}</span> },
    { id: "created", label: "Created", width: 160, sort: "created", cell: (e) => ago(e.creation_time) },
    { id: "id", label: "Experiment ID", width: 140, cell: (e) => <span className="mono text-[12px]">{e.experiment_id}</span> },
    { id: "location", label: "Artifact location", width: 260, cell: (e) => <span className="mono text-[12px] text-[var(--muted)]">{e.artifact_location}</span> },
  ], []);
  const shown = columns.filter((c) => visibleIds.includes(c.id));
  const fallbackWidth = useCallback((id: string) => columns.find((c) => c.id === id)?.width ?? 160, [columns]);
  const { width, startDrag } = useColumnWidths("ml.experiments.list.widths", fallbackWidth);

  // The scope (recent / mine / all) narrows the list for every tab, so the tab counts describe the rows a click on the tab would show.
  const scoped = useMemo(() => {
    const keep = (e: Experiment) => scope === "all" || deleted
      || (scope === "mine" ? e.owned_by_me : recent.includes(e.experiment_id) || now - (e.last_update_time ?? 0) < RECENT_WINDOW_MS);
    return (list.data?.items ?? []).filter(keep);
  }, [list.data, scope, deleted, recent, now]);
  const counts = useMemo(() => ({
    all: scoped.length, agents: scoped.filter((e) => e.type === "agents").length, machine_learning: scoped.filter((e) => e.type === "machine_learning").length,
  }), [scoped]);
  const rows = useMemo(() => {
    const value = (e: Experiment): string | number => {
      switch (sort.key) {
        case "name": return e.name.toLowerCase();
        case "type": return e.type;
        case "description": return e.description.toLowerCase();
        case "created_by": return (e.created_by ?? "").toLowerCase();
        case "runs": return e.run_count ?? -1;
        case "created": return e.creation_time ?? 0;
        default: return e.last_update_time ?? 0;
      }
    };
    const dir = sort.dir === "ASC" ? 1 : -1;
    return scoped.filter((e) => tab === "all" || e.type === tab).sort((a, b) => (value(a) < value(b) ? -dir : value(a) > value(b) ? dir : 0));
  }, [scoped, tab, sort]);

  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const current = Math.min(page, pages - 1);
  const pageRows = rows.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE);
  const allChecked = pageRows.length > 0 && pageRows.every((e) => selected.has(e.experiment_id));
  const pick = (id: string, on: boolean) => setSelected((s) => { const n = new Set(s); if (on) n.add(id); else n.delete(id); return n; });
  const toggleSort = (key: SortKey) => setSort((s) => (s.key === key ? { key, dir: s.dir === "ASC" ? "DESC" : "ASC" } : { key, dir: key === "last_modified" || key === "created" || key === "runs" ? "DESC" : "ASC" }));

  async function restore(e: Experiment) {
    try { await api(`/api/experiments/${enc(e.experiment_id)}/restore`, { method: "POST" }); toast.success("Experiment restored"); list.reload(); } catch (err) { toast.error(err); }
  }

  const total = list.data?.items.length ?? 0;
  const filtered = text !== "" || tab !== "all" || (scope !== "all" && !deleted);
  const loading = !list.data && !list.error;
  const clearFilters = () => { setText(""); setTab("all"); setScope("all"); setPage(0); };
  const th = "border-b border-[var(--line)] bg-[var(--bg)] text-[12px] font-semibold tracking-wide text-[var(--muted)]";
  const check = "size-4 cursor-pointer accent-[var(--accent)] disabled:cursor-not-allowed";

  return (
    <Page>
      <PageHeader
        icon={<FlaskConical />} iconHue="violet" title="Experiments"
        description="Track runs, compare models and inspect agent traces logged with MLflow."
        actions={<>
          <Menu align="end" width={400} disabled={!canChange} trigger={<Button variant="primary" icon={<Plus />} iconRight={<ChevronDown />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}>Create experiment</Button>}
            items={[
              { label: "Agents", description: "Build and improve GenAI apps and agents with MLflow", icon: <Bot />, onSelect: () => setCreate("agents") },
              { label: "Machine learning", description: "Train a custom classical or deep learning model", icon: <FlaskConical />, onSelect: () => setCreate("machine_learning") },
              { type: "separator" },
              { label: "Train sample model", description: trainBlock ?? "Fit a model on a warehouse table and log it as a run", icon: <Sparkles />, disabled: trainBlock !== undefined, onSelect: () => setTrain(true) },
            ]} />
        </>}
        tabs={<Tabs tabs={TABS.map((t) => ({ ...t, count: list.data ? counts[t.value] : undefined }))} value={tab} onChange={(t) => { setTab(t); setPage(0); }} />} />

      <ExperimentBanner />
      {server.data && !server.data.running && (
        <Banner>The MLflow tracking server starts on first use. Loading this list starts it, which takes about 10 seconds.</Banner>
      )}

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <SearchInput value={text} onValueChange={(v) => { setText(v); setPage(0); }} placeholder="Filter experiments" aria-label="Filter experiments" wrapperClassName="w-[320px] max-w-full" />
        {!deleted && <ButtonGroup<Scope> value={scope} onChange={(s) => { setScope(s); setPage(0); }} options={[{ value: "recent", label: "Recent" }, { value: "mine", label: "Owned by me" }, { value: "all", label: "All" }]} />}
        <ColumnChooser columns={columns.map((c) => ({ id: c.id, label: c.label }))} visible={visibleIds} onChange={setChosen} />
        <CheckToggle checked={deleted} onChange={(v) => { setDeleted(v); setSelected(new Set()); setPage(0); }}>Show deleted</CheckToggle>
        {selected.size > 0 && !deleted && canChange && (
          <div className="ml-auto flex items-center gap-2">
            <span className="text-[var(--muted)]">{selected.size} selected</span>
            <Button variant="danger" onClick={() => setRemove(rows.filter((e) => selected.has(e.experiment_id)))}>Delete {selected.size}</Button>
          </div>
        )}
      </div>

      {list.error && !list.data && <ErrorState title="Could not load experiments" message={list.error} onRetry={list.reload} />}
      {list.error && list.data && <Banner tone="warn">The list could not be refreshed: {list.error}</Banner>}

      {(list.data || loading) && (
        <div className="relative overflow-x-auto rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
          <table aria-busy={loading || undefined} className="border-separate border-spacing-0 text-[13px]" style={{ tableLayout: "fixed", width: "100%", minWidth: 36 + 40 + shown.reduce((n, c) => n + width(c.id), 0) }}>
            <colgroup>
              <col style={{ width: 36 }} />
              {shown.map((c) => <col key={c.id} style={{ width: width(c.id) }} />)}
              <col style={{ width: 40 }} />
            </colgroup>
            <thead>
              <tr className="h-[var(--row-h)]">
                <th className={`${th} pl-3 text-left`}>
                  <input type="checkbox" className={check} aria-label="Select all experiments" checked={allChecked} disabled={deleted || !canChange || pageRows.length === 0}
                    onChange={(e) => setSelected((s) => { const n = new Set(s); pageRows.forEach((r) => (e.target.checked ? n.add(r.experiment_id) : n.delete(r.experiment_id))); return n; })} />
                </th>
                {shown.map((c) => (
                  <th key={c.id} scope="col" aria-sort={c.sort && sort.key === c.sort ? (sort.dir === "ASC" ? "ascending" : "descending") : undefined} className={`${th} relative px-3 text-left ${c.sort && sort.key === c.sort ? "text-[var(--text)]" : ""}`}>
                    {c.sort ? (
                      <button type="button" className="inline-flex max-w-full cursor-pointer items-center gap-1 hover:text-[var(--text)]" onClick={() => toggleSort(c.sort!)}>
                        <span className="truncate">{c.label}</span>
                        {sort.key === c.sort && (sort.dir === "ASC" ? <ArrowUp size={12} className="shrink-0 text-[var(--accent-text)]" /> : <ArrowDown size={12} className="shrink-0 text-[var(--accent-text)]" />)}
                      </button>
                    ) : <span className="truncate">{c.label}</span>}
                    <ResizeHandle label={c.label} onStart={(e) => startDrag(c.id, width(c.id), e)} />
                  </th>
                ))}
                <th className={th}><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {loading && Array.from({ length: 6 }, (_, i) => (
                <tr key={i} className="h-[var(--row-h)]">
                  <td className="border-b border-[var(--divider)] pl-3"><Skeleton className="size-4" /></td>
                  {shown.map((c, ci) => <td key={c.id} className="border-b border-[var(--divider)] px-3"><Skeleton className="h-3" style={{ width: `${[72, 46, 84, 54, 64][(i + ci) % 5]}%` }} /></td>)}
                  <td className="border-b border-[var(--divider)]" />
                </tr>
              ))}
              {pageRows.map((e) => {
                const on = selected.has(e.experiment_id);
                return (
                  <tr key={e.experiment_id} className={`h-[var(--row-h)] hover:bg-[var(--hover)] ${on ? "bg-[var(--selected)]" : ""}`}>
                    <td className="border-b border-[var(--divider)] pl-3"><input type="checkbox" className={check} aria-label={`Select ${e.name}`} checked={on} disabled={deleted || !canChange} onChange={(ev) => pick(e.experiment_id, ev.target.checked)} /></td>
                    {shown.map((c) => <td key={c.id} className="truncate border-b border-[var(--divider)] px-3 py-1" title={c.id === "description" ? e.description : undefined}>{c.cell(e)}</td>)}
                    <td className="border-b border-[var(--divider)] text-right">
                      <Menu align="end" trigger={<IconButton label={`Actions for ${e.name}`} icon={<MoreVertical />} size="sm" />}
                        items={e.lifecycle_stage === "deleted"
                          ? (canChange ? [{ label: "Restore", onSelect: () => restore(e) }] : [])
                          : [
                            ...(canChange ? [{ label: "Rename", onSelect: () => setRename(e) }, { label: "Permissions", onSelect: () => setPermissions(e) }] : []),
                            ...(canChange ? [{ type: "separator" as const }, { label: "Delete", danger: true, onSelect: () => setRemove([e]) }] : []),
                          ]} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {list.data && rows.length === 0 && (
            total === 0 && !search && !deleted ? (
              <EmptyState art="chart" title="No experiments yet" description="Create one, or train a sample model to log your first run."
                action={<div className="flex gap-2"><Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON} onClick={() => setCreate("machine_learning")}>Create experiment</Button><Button disabled={trainBlock !== undefined} title={trainBlock} onClick={() => setTrain(true)}>Train sample model</Button></div>} />
            ) : deleted && !filtered && !search ? <EmptyState art="folder" compact title="No deleted experiments" description="Experiments you delete stay here until they are restored." />
              : <EmptyState art="search" compact title="No experiments match" description="Try a different keyword or adjust the filters." action={<Button onClick={clearFilters}>Clear filters</Button>} />
          )}
        </div>
      )}
      {rows.length > PAGE_SIZE && (
        <div className="flex items-center justify-between gap-4 py-3 text-[13px]">
          <span className="tnum text-[var(--muted)]">{current * PAGE_SIZE + 1}-{Math.min(rows.length, (current + 1) * PAGE_SIZE)} of {rows.length}</span>
          <div className="flex gap-2">
            <Button size="sm" disabled={current === 0} onClick={() => setPage(current - 1)}>Previous</Button>
            <Button size="sm" disabled={current >= pages - 1} onClick={() => setPage(current + 1)}>Next</Button>
          </div>
        </div>
      )}

      {train && <TrainDialog onClose={() => setTrain(false)} onFinished={list.reload} />}
      {create && <CreateExperimentDialog initialType={create} onClose={closeCreate} onCreated={(e) => router.push(`/experiments/${e.experiment_id}`)} />}
      {rename && <RenameExperimentDialog experiment={rename} onClose={() => setRename(null)} onRenamed={() => { setRename(null); list.reload(); }} />}
      {permissions && <ObjectAccessDialog open kind="experiment" objectId={permissions.experiment_id} title={permissions.name} onClose={() => setPermissions(null)} />}
      {remove && (
        <ConfirmDialog title={remove.length === 1 ? "Delete experiment?" : `Delete ${remove.length} experiments?`} confirmLabel="Delete"
          message={remove.length === 1
            ? <>Deletes <b className="text-[var(--text)]">{remove[0].name}</b> and hides its runs. You can restore it later from Show deleted.</>
            : <>Deletes the {remove.length} selected experiments and hides their runs. You can restore them later from Show deleted.</>}
          onCancel={() => setRemove(null)}
          onConfirm={async () => {
            for (const e of remove) await api(`/api/experiments/${enc(e.experiment_id)}`, { method: "DELETE" });
            toast.success(remove.length === 1 ? "Experiment deleted" : `Deleted ${remove.length} experiments`);
            setRemove(null); setSelected(new Set()); list.reload();
          }} />
      )}
    </Page>
  );
}
