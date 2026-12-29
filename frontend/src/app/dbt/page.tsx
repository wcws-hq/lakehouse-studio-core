// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, FlaskConical, Hammer, Play, Plus, Settings } from "lucide-react";
import { api } from "@/app/lib";
import { useHasPermission } from "@/components/auth/session";
import { Button, Dialog, IconButton, Menu, PageHeader, Tabs, toast } from "@/components/shell";
import { useFetch } from "@/components/jobs/ui";
import { LearnMore } from "@/components/help/LearnMore";
import BottomRunPanel from "./_components/BottomRunPanel";
import Docs from "./_components/Docs";
import FileEditor from "./_components/FileEditor";
import { ResourceTree } from "./_components/Explorer";
import Freshness from "./_components/Freshness";
import Lineage from "./_components/Lineage";
import ResourceDetail from "./_components/ResourceDetail";
import RunDialog from "./_components/RunDialog";
import Runs from "./_components/Runs";
import SettingsDialog from "./_components/SettingsDialog";
import { ACTIVE, DEFAULT_SETTINGS, EDIT_DENIED, RUN_DENIED, runPreset, type DbtRun, type Detail, type EditTarget, type FileInfo, type FileWrite, type Project, type Resource, type ResourceType, type RunPreset, type RunSettings } from "./_components/types";

type Tab = "project" | "runs" | "docs" | "freshness";
const SETTINGS_KEY = "ls-dbt-run-settings";
const FULL_REFRESH = ["seed", "run", "build"];
const ALL_TYPES: ResourceType[] = ["model", "seed", "snapshot", "source", "test", "macro"];

function readSettings(): RunSettings {
  try { return { ...DEFAULT_SETTINGS, ...(JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}") as Partial<RunSettings>) }; } catch { return DEFAULT_SETTINGS; }
}

export default function DbtPage() {
  const [tab, setTab] = useState<Tab>("project");
  const canRun = useHasPermission("code.execute"); // starting a run, reading its log and cancelling it all need it; the server answers 403 otherwise
  const [selected, setSelected] = useState<string | null>(null);
  const [docSelected, setDocSelected] = useState<string | null>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const [preset, setPreset] = useState<RunPreset | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settings, setSettings] = useState<RunSettings>(DEFAULT_SETTINGS);
  const [outputOpen, setOutputOpen] = useState(true);
  const [compileId, setCompileId] = useState<number | null>(null);
  const [edit, setEdit] = useState<EditTarget | null>(null);
  const [editKey, setEditKey] = useState(0);
  const [pendingLeave, setPendingLeave] = useState<(() => void) | null>(null);
  const dirty = useRef(false);
  const project = useFetch<Project>("/api/dbt/project");
  const resources = useFetch<Resource[]>("/api/dbt/resources", 5000);
  const files = useFetch<{ files: FileInfo[]; read_only: string | null }>("/api/dbt/files");
  const runs = useFetch<DbtRun[]>("/api/dbt/runs?limit=100", 2000);

  useEffect(() => {
    // Stored settings are read after mount so server and client markup agree.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSettings(readSettings());
  }, []);

  const p = project.data;
  const parseError = [project.error, resources.error].find((e) => e?.startsWith("The dbt project does not parse")) ?? null; // the tree is unavailable: the files stay editable
  const error = parseError ? runs.error : project.error ?? resources.error ?? runs.error;
  const fixable = parseError ? [...new Set(parseError.match(/(?:models|seeds|macros|tests|snapshots)\/[\w./-]+\.(?:sql|ya?ml|csv|md)/g) ?? [])] : [];
  const list = resources.data ?? [];
  const current = list.find((r) => r.unique_id === selected) ?? null;
  const currentPreset = current ? runPreset(current) : null;
  const finished = useMemo(() => Math.max(0, ...(runs.data ?? []).filter((r) => !ACTIVE.includes(r.status)).map((r) => r.id)), [runs.data]);
  const compiling = compileId !== null && !!runs.data?.some((r) => r.id === compileId && ACTIVE.includes(r.status));

  const starting = useRef(false);
  const start = useCallback(async (command: string, select?: string | null) => {
    if (starting.current) return null;
    starting.current = true;
    try {
      const run = await api<DbtRun>("/api/dbt/runs", {
        method: "POST",
        body: JSON.stringify({
          command, select: select ?? null, full_refresh: settings.fullRefresh && FULL_REFRESH.includes(command),
          vars: settings.vars.trim() || null, threads: settings.threads.trim() ? Number(settings.threads) : null,
        }),
      });
      runs.reload();
      setRunId(run.id);
      setOutputOpen(true);
      toast.success(`dbt ${command} started`);
      return run;
    } catch (e) { toast.error(e); return null; } finally { starting.current = false; }
  }, [settings, runs]);

  function started(run: DbtRun) {
    setPreset(null);
    runs.reload();
    setRunId(run.id);
    setOutputOpen(true);
    if (tab !== "project") setTab("runs");
  }

  async function dispatch(command: string, select?: string | null) {
    const run = await start(command, select);
    if (run && tab !== "project") setTab("runs");
  }

  async function compileOne(d: Detail) {
    const run = await start("compile", d.name);
    if (run) setCompileId(run.id);
  }

  const runSelected = useCallback(() => { if (currentPreset) void start(currentPreset.command, currentPreset.select); }, [currentPreset, start]);
  const actions = useRef({ runSelected, start });
  useEffect(() => { actions.current = { runSelected, start }; });
  useEffect(() => {
    if (tab !== "project" || !canRun) return;
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || e.key !== "Enter" || e.repeat || document.querySelector('[role="dialog"]')) return;
      e.preventDefault();
      if (e.shiftKey) void actions.current.start("build"); else actions.current.runSelected();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tab, canRun]);

  /** Runs `go`, after asking when the editor holds changes that were not saved. */
  const leave = useCallback((go: () => void) => { if (dirty.current) setPendingLeave(() => go); else go(); }, []);
  const openEditor = (target: EditTarget) => leave(() => { setEdit(target); setEditKey((k) => k + 1); setTab("project"); });
  const closeEditor = useCallback(() => { dirty.current = false; setEdit(null); }, []);
  const onDirty = useCallback((d: boolean) => { dirty.current = d; }, []);
  const saved = useCallback((w: FileWrite) => {
    resources.reload();
    files.reload();
    project.reload();
    const made = w.resources.find((r) => r.resource_type === "model" || r.resource_type === "seed" || r.resource_type === "snapshot" || r.resource_type === "source") ?? w.resources[0];
    if (made) setSelected(made.unique_id);
    if (edit?.kind !== "file") { setEdit({ kind: "file", path: w.path }); setEditKey((k) => k + 1); } // a new file is an existing one from now on
  }, [resources, files, project, edit?.kind]);
  const deleted = useCallback(() => { closeEditor(); setSelected(null); resources.reload(); files.reload(); project.reload(); }, [closeEditor, resources, files, project]);
  const editReason = files.data?.read_only ?? null;
  const canEdit = canRun && !editReason;
  const newDenied = !canRun ? EDIT_DENIED : editReason ?? undefined;

  const openRun = (id: number) => { setRunId(id); setTab("runs"); };
  const openResource = (uid: string) => leave(() => { closeEditor(); setSelected(uid); setTab("project"); });

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader className="mb-0 shrink-0 px-4 pt-4" icon={<Hammer />} iconHue="amber" title="dbt Project"
        description={p ? `${p.name} · dbt ${p.dbt_version} · ${p.adapter ?? "no adapter"}` : parseError ? "The project does not parse" : "Loading the project"}
        actions={
          <>
            <LearnMore doc="dbt" anchor="the-dbt-project-page" />
            <Menu align="end" disabled={!canEdit} trigger={<Button icon={<Plus />} iconRight={<ChevronDown />} disabled={!canEdit} title={newDenied}>New</Button>}
              items={[
                { label: "New model", description: "A SQL select that dbt builds", onSelect: () => openEditor({ kind: "new", type: "model" }) },
                { label: "New source", description: "Declare a warehouse table", onSelect: () => openEditor({ kind: "source" }) },
                { type: "separator" },
                { label: "New seed", description: "A small CSV loaded by dbt seed", onSelect: () => openEditor({ kind: "new", type: "seed" }) },
                { label: "New macro", description: "Reusable Jinja", onSelect: () => openEditor({ kind: "new", type: "macro" }) },
              ]} />
            <IconButton label="Project settings" icon={<Settings />} onClick={() => setSettingsOpen(true)} />
            <Button icon={<FlaskConical />} disabled={!canRun} title={canRun ? "Compile the whole project without running it" : RUN_DENIED} onClick={() => void dispatch("compile")}>Dry run</Button>
            <Button icon={<Play />} disabled={!canRun || !currentPreset} onClick={runSelected}
              title={!canRun ? RUN_DENIED : currentPreset ? `dbt ${currentPreset.command} --select ${currentPreset.select} (Cmd+Enter)` : "Select a model, seed, snapshot, test or source on the Project tab"}>Run selected</Button>
            <div className="flex">
              <Button variant="primary" icon={<Play />} className="rounded-r-none" disabled={!canRun} title={canRun ? "dbt build for the whole project (Shift+Cmd+Enter)" : RUN_DENIED} onClick={() => void dispatch("build")}>Run</Button>
              <Menu align="end" disabled={!canRun} trigger={<button type="button" aria-label="More ways to run" disabled={!canRun} title={canRun ? undefined : RUN_DENIED} className="ls-primary inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-r border-l border-white/25 disabled:cursor-not-allowed disabled:opacity-50"><ChevronDown size={16} /></button>}
                items={[
                  { label: "Run dbt...", onSelect: () => setPreset({ command: "build" }) },
                  { type: "separator" },
                  { label: "Run models", description: "dbt run", onSelect: () => void dispatch("run") },
                  { label: "Run tests", description: "dbt test", onSelect: () => void dispatch("test") },
                  { label: "Load seeds", description: "dbt seed", onSelect: () => void dispatch("seed") },
                  { label: "Take snapshots", description: "dbt snapshot", onSelect: () => void dispatch("snapshot") },
                  { label: "Check source freshness", onSelect: () => void dispatch("source freshness") },
                  { type: "separator" },
                  { label: "Generate docs", onSelect: () => void dispatch("docs generate") },
                  { label: "Parse project", onSelect: () => void dispatch("parse") },
                ]} />
            </div>
          </>
        }
        tabs={
          <Tabs<Tab> value={tab} onChange={(t) => leave(() => { closeEditor(); setTab(t); })}
            tabs={[{ value: "project", label: "Project" }, { value: "runs", label: "Runs", count: runs.data?.length || undefined }, { value: "docs", label: "Docs" }, { value: "freshness", label: "Source freshness" }]}
            trailing={p && (
              <span className="hidden gap-3 text-[12px] text-[var(--muted)] lg:flex">
                <span><b className="font-semibold text-[var(--text)]">{p.counts.model}</b> models</span>
                <span><b className="font-semibold text-[var(--text)]">{p.counts.seed}</b> seeds</span>
                {p.counts.snapshot > 0 && <span><b className="font-semibold text-[var(--text)]">{p.counts.snapshot}</b> snapshots</span>}
                <span><b className="font-semibold text-[var(--text)]">{p.counts.source}</b> sources</span>
                <span><b className="font-semibold text-[var(--text)]">{p.counts.test}</b> tests</span>
                <span><b className="font-semibold text-[var(--text)]">{p.counts.macro}</b> {p.counts.macro === 1 ? "macro" : "macros"}</span>
              </span>
            )} />
        } />
      {parseError && (
        <div role="alert" className="mx-4 my-2 max-h-48 overflow-auto rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">
          <pre className="whitespace-pre-wrap font-sans">{parseError}</pre>
          {canEdit && fixable.length > 0 && <div className="mt-2 flex flex-wrap gap-2">{fixable.map((f) => <Button key={f} size="sm" onClick={() => openEditor({ kind: "file", path: f })}>Open {f}</Button>)}</div>}
        </div>
      )}
      {error && <div role="alert" className="mx-4 my-2 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">{error}</div>}
      <div className="min-h-0 flex-1">
        {tab === "project" && (
          <div className="flex h-full min-h-0 max-md:flex-col">
            {parseError ? (
              <aside className="flex h-full w-[300px] shrink-0 flex-col border-r border-[var(--divider)] max-md:h-2/5 max-md:w-full" aria-label="Project files">
                <h2 className="flex h-10 shrink-0 items-center pl-3 text-[13px] font-semibold">Project files</h2>
                <div className="min-h-0 flex-1 overflow-auto px-1 pb-3">
                  {(files.data?.files ?? []).map((f) => (
                    <button key={f.path} type="button" disabled={!canEdit} title={canEdit ? `Open ${f.path}` : EDIT_DENIED} onClick={() => openEditor({ kind: "file", path: f.path })}
                      className="mono flex h-7 w-full cursor-pointer items-center truncate rounded px-2 text-left hover:bg-[var(--hover)] disabled:cursor-not-allowed disabled:opacity-60">{f.path}</button>
                  ))}
                </div>
              </aside>
            ) : <ResourceTree className="max-md:h-2/5 max-md:w-full max-md:border-b max-md:border-r-0" resources={list} types={ALL_TYPES} selected={selected} onSelect={(uid) => leave(() => { closeEditor(); setSelected(uid); })} showStatus onRun={canRun ? (r) => { const x = runPreset(r); if (x) void start(x.command, x.select); } : undefined} />}
            <div className="flex min-w-0 flex-1 flex-col">
              <div className="min-h-0 flex-1">
                {edit
                  ? <FileEditor key={editKey} target={edit} canEdit={canEdit} readOnlyReason={editReason} resources={list} files={files.data?.files ?? []} onSaved={saved} onDeleted={deleted}
                      onClose={() => leave(closeEditor)} onDirty={onDirty} onRun={(command, select) => void start(command, select)} />
                  : selected
                    ? <ResourceDetail uid={selected} docs={false} refresh={finished} compiling={compiling} canRun={canRun} canEdit={canEdit} editDenied={newDenied} projectName={p?.name} onSelect={setSelected} onRun={setPreset} onCompile={(d) => void compileOne(d)} onOpenRun={openRun} onEdit={(path) => openEditor({ kind: "file", path })} />
                    : <Lineage key="project" uid={null} onSelect={setSelected} />}
              </div>
              <BottomRunPanel runs={runs.data} focusId={runId} onFocus={setRunId} open={outputOpen} onOpen={setOutputOpen} onViewAll={() => { setTab("runs"); }} onSelectResource={openResource} onChanged={runs.reload} />
            </div>
          </div>
        )}
        {tab === "runs" && <Runs runs={runs.data} reload={runs.reload} selectedId={runId} onSelect={setRunId} onSelectResource={openResource} />}
        {tab === "docs" && <Docs project={p} selected={docSelected} onSelect={setDocSelected} canRun={canRun} onGenerate={() => void dispatch("docs generate")} refresh={finished} />}
        {tab === "freshness" && <Freshness canRun={canRun} onOpenRun={openRun} />}
      </div>
      {pendingLeave && (
        <Dialog title="Discard unsaved changes?" width={420} onClose={() => setPendingLeave(null)}
          footer={<><Button onClick={() => setPendingLeave(null)}>Keep editing</Button><Button variant="danger" onClick={() => { const go = pendingLeave; setPendingLeave(null); dirty.current = false; go(); }}>Discard changes</Button></>}>
          <p>The file in the editor has changes that were not saved. They are lost if you leave.</p>
        </Dialog>
      )}
      {preset && <RunDialog key={`${preset.command}:${preset.select}`} preset={preset} project={p} settings={settings} onClose={() => setPreset(null)} onStarted={started} />}
      {settingsOpen && <SettingsDialog project={p} settings={settings} onClose={() => setSettingsOpen(false)} onSave={(s) => { setSettings(s); localStorage.setItem(SETTINGS_KEY, JSON.stringify(s)); toast.success("Project settings saved"); }} />}
    </div>
  );
}
