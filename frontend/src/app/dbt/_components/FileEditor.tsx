// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CircleCheck, FlaskConical, Play, Save, Trash2, X } from "lucide-react";
import { api, ApiError } from "@/app/lib";
import { Badge, Button, Dialog, Field, Input, Select, Skeleton, Tabs, copyText, toast } from "@/components/shell";
import SourceForm from "./SourceForm";
import { EDIT_DENIED, type Check, type EditTarget, type FileInfo, type FileRead, type FileWrite, type Impact, type Resource } from "./types";

// Monaco needs the browser, so it loads on demand (the editor the hosted apps and workspace files use).
const CodeEditor = dynamic(() => import("@/components/apps/CodeEditor"), {
  ssr: false,
  loading: () => <div role="status" className="grid h-full place-items-center text-[var(--muted)]"><Skeleton className="h-4 w-48" /></div>,
});

const NAME = /^[A-Za-z_][A-Za-z0-9_]{0,62}$/;
const MATERIALIZATIONS = [{ value: "view", label: "view" }, { value: "table", label: "table" }, { value: "incremental", label: "incremental" }];

function starter(type: "model" | "seed" | "macro", name: string, materialization: string, from: string): string {
  if (type === "seed") return "id,name\n1,example\n";
  if (type === "macro") return `{% macro ${name || "my_macro"}(column_name) %}\n    ${"{{ column_name }}"}\n{% endmacro %}\n`;
  const config = materialization === "incremental" ? "{{ config(materialized='incremental', unique_key='id') }}" : `{{ config(materialized='${materialization}') }}`;
  return `${config}\n\n${from ? `select * from ${from}` : "select 1 as id"}\n`;
}

/** The place a model, seed or macro file is shown or created, with save, check, run and delete. */
export default function FileEditor({ target, canEdit, readOnlyReason, resources, files, onSaved, onDeleted, onClose, onDirty, onRun }: {
  target: EditTarget; canEdit: boolean; readOnlyReason: string | null; resources: Resource[]; files: FileInfo[];
  onSaved: (w: FileWrite) => void; onDeleted: (path: string) => void; onClose: () => void; onDirty: (dirty: boolean) => void; onRun: (command: string, select: string) => void;
}) {
  const existing = target.kind === "file";
  const newType = target.kind === "new" ? target.type : null;
  const [loaded, setLoaded] = useState<FileRead | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [touched, setTouched] = useState(false);
  const [name, setName] = useState("");
  const [folder, setFolder] = useState(newType === "model" ? "models" : newType === "seed" ? "seeds" : "macros");
  const [materialization, setMaterialization] = useState("view");
  const [from, setFrom] = useState("");
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [check, setCheck] = useState<Check | null>(null);
  const [tab, setTab] = useState<"guided" | "yaml">("guided");
  const [source, setSource] = useState<{ path: string; etag: string | null; exists: boolean; content: string } | null>(null);
  const [asking, setAsking] = useState<"delete" | null>(null);
  const [tick, setTick] = useState(0);
  const busy = useRef(false);

  const isSource = target.kind === "source";
  const path = existing ? target.path : isSource ? source?.path ?? "" : `${folder}/${name}.${newType === "seed" ? "csv" : "sql"}`;
  // A new model, seed or macro shows a starter that follows its controls until the person types in the editor.
  const starterText = target.kind === "new" ? starter(target.type, name, materialization, from) : null;
  const draft = starterText !== null && !touched ? starterText : text;
  const dirty = canEdit && (existing ? loaded !== null && draft !== loaded.content : isSource ? source !== null : touched || name !== "");
  const nameError = newType && name !== "" && !NAME.test(name) ? "Use letters, digits and _, starting with a letter or _." : null;

  useEffect(() => { onDirty(dirty); }, [dirty, onDirty]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  useEffect(() => {
    if (target.kind !== "file") return;
    let alive = true;
    api<FileRead>(`/api/dbt/files/content?path=${encodeURIComponent(target.path)}`, { quiet: true })
      .then((f) => { if (alive) { setLoaded(f); setText(f.content); setLoadError(null); setConflict(false); setError(null); setCheck(null); } })
      .catch((e: Error) => { if (alive) setLoadError(e.message); });
    return () => { alive = false; };
  }, [target, tick]);

  const model = target.kind === "new" && target.type === "model";
  const fromOptions = useMemo(() => [
    { value: "", label: "Nothing (select 1)" },
    ...resources.filter((r) => r.resource_type === "source").map((r) => ({ value: `{{ source('${r.name.split(".")[0]}', '${r.name.split(".").slice(1).join(".")}') }}`, label: `source ${r.name}` })),
    ...resources.filter((r) => r.resource_type === "model" || r.resource_type === "seed").map((r) => ({ value: `{{ ref('${r.name}') }}`, label: `${r.resource_type} ${r.name}` })),
  ], [resources]);
  const folders = useMemo(() => {
    const top = newType === "seed" ? "seeds" : newType === "macro" ? "macros" : "models";
    const dirs = new Set([top]);
    for (const f of files) if (f.path.startsWith(`${top}/`)) { const d = f.path.slice(0, f.path.lastIndexOf("/")); dirs.add(d); }
    return [...dirs].sort().map((d) => ({ value: d, label: d }));
  }, [files, newType]);

  const modelName = useMemo(() => {
    const stem = path.split("/").pop()?.replace(/\.[^.]+$/, "") ?? "";
    return stem;
  }, [path]);
  const runnable = path.startsWith("models/") && path.endsWith(".sql") ? { command: "run", select: modelName } : path.startsWith("seeds/") ? { command: "seed", select: modelName } : null;

  const save = useCallback(async (overwrite = false): Promise<FileWrite | null> => {
    if (busy.current || !canEdit || (!dirty && !overwrite && existing)) return null;
    if (!path || (newType && !NAME.test(name))) { setError(newType && !name ? "Give the file a name." : "Fix the name first."); return null; }
    busy.current = true;
    setSaving(true);
    setError(null);
    let replacing = false;
    try {
      let etag = existing ? loaded?.etag ?? null : isSource && source?.exists ? source.etag : null;
      if (overwrite && existing) etag = (await api<FileRead>(`/api/dbt/files/content?path=${encodeURIComponent(path)}`, { quiet: true })).etag;
      replacing = etag !== null;
      const w = await api<FileWrite>("/api/dbt/files", { method: replacing ? "PUT" : "POST", body: JSON.stringify({ path, content: draft, ...(replacing ? { etag } : {}) }), quiet: true });
      setConflict(false);
      setCheck(null);
      if (existing) setLoaded({ ...(loaded as FileRead), content: draft, etag: w.etag, size: w.size });
      else if (isSource) setSource((s) => (s ? { ...s, etag: w.etag, exists: true, content: draft } : s));
      else setTouched(false);
      onSaved(w);
      if (w.parse_error) setError(`Saved, but dbt cannot parse the project now:\n${w.parse_error.split("\n").slice(-8).join("\n")}`);
      else toast.success(w.changed ? `Saved ${path}` : "Nothing to save: the file already has this text");
      return w;
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && replacing) setConflict(true);
      else setError(e instanceof Error ? e.message : String(e));
      return null;
    } finally { busy.current = false; setSaving(false); }
  }, [canEdit, dirty, existing, isSource, path, newType, name, loaded, source, draft, onSaved]);

  const saveRef = useRef(save);
  useEffect(() => { saveRef.current = save; });

  async function validate() {
    setChecking(true);
    setCheck(null);
    try { setCheck(await api<Check>("/api/dbt/files/validate", { method: "POST", body: JSON.stringify({ path, content: draft }), quiet: true })); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setChecking(false); }
  }

  async function saveAndRun() {
    const w = await save();
    if (w && !w.parse_error && runnable) onRun(runnable.command, runnable.select);
  }

  if (loadError) {
    return (
      <div role="alert" className="m-4 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">
        <p>{loadError}</p>
        <Button size="sm" className="mt-2" onClick={onClose}>Close</Button>
      </div>
    );
  }
  if (existing && !loaded) return <div role="status" aria-label="Loading file" className="space-y-3 p-4"><Skeleton className="h-6 w-64" /><Skeleton className="h-[50vh] w-full" /></div>;

  const markers = (check?.issues ?? []).filter((i) => i.line && i.path === path).map((i) => ({ line: i.line!, message: i.message }));
  const showSourceForm = isSource && tab === "guided";
  const title = existing ? path : isSource ? "New source" : newType ? `New ${newType}` : "";

  return (
    <div className="flex h-full min-h-0 flex-col" aria-label="dbt file editor">
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-[var(--divider)] px-4 py-2">
        <h2 className="mono min-w-0 truncate text-[14px] font-semibold" title={path || title}>{title}</h2>
        {dirty && <span role="img" aria-label="Unsaved changes" title="Unsaved changes" className="size-2 shrink-0 rounded-full bg-[var(--accent)]" />}
        {!canEdit && <Badge>Read only</Badge>}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Button size="sm" icon={<FlaskConical />} loading={checking} disabled={!canEdit || !draft.trim() || !path} title={canEdit ? "Check the file with dbt without saving it" : EDIT_DENIED} onClick={() => void validate()}>Validate</Button>
          <Button size="sm" variant="primary" icon={<Save />} loading={saving} disabled={!canEdit || (!dirty && existing)} title={!canEdit ? EDIT_DENIED : "Save (Cmd+S or Ctrl+S)"} onClick={() => void save()}>Save</Button>
          {runnable && <Button size="sm" icon={<Play />} disabled={!canEdit || saving} title={canEdit ? `Save, then dbt ${runnable.command} --select ${runnable.select}` : EDIT_DENIED} onClick={() => void saveAndRun()}>Save and run</Button>}
          {existing && <Button size="sm" variant="danger" icon={<Trash2 />} disabled={!canEdit} title={canEdit ? "Delete this file" : EDIT_DENIED} onClick={() => setAsking("delete")}>Delete</Button>}
          <Button size="sm" variant="ghost" icon={<X />} onClick={onClose}>Close</Button>
        </div>
      </div>
      {readOnlyReason && <div className="shrink-0 border-b border-[var(--divider)] bg-[var(--surface-1)] px-4 py-1.5 text-[12px] text-[var(--muted)]">{readOnlyReason}</div>}
      {!canEdit && !readOnlyReason && <div className="shrink-0 border-b border-[var(--divider)] bg-[var(--surface-1)] px-4 py-1.5 text-[12px] text-[var(--muted)]">{EDIT_DENIED}</div>}
      {conflict && (
        <div role="alert" className="flex shrink-0 flex-wrap items-center gap-2 border-b border-[var(--err)] bg-[var(--err-bg)] px-4 py-2 text-[13px]">
          <span className="min-w-0 flex-1 basis-64">This file was changed by someone else after you opened it, so your changes were not saved. Keep a copy of your text before you choose.</span>
          <Button size="sm" onClick={() => copyText(draft, "Your text")}>Copy my text</Button>
          <Button size="sm" onClick={() => { setTick((t) => t + 1); }}>Load their version</Button>
          <Button size="sm" variant="danger" loading={saving} onClick={() => void save(true)}>Replace theirs with mine</Button>
        </div>
      )}
      {error && <div role="alert" className="max-h-40 shrink-0 overflow-auto whitespace-pre-wrap border-b border-[var(--err)] bg-[var(--err-bg)] px-4 py-2 text-[13px]">{error}</div>}

      {!existing && !isSource && (
        <div className="flex shrink-0 flex-wrap items-start gap-3 border-b border-[var(--divider)] px-4 py-3">
          <Field label={newType === "macro" ? "Macro name" : newType === "seed" ? "Seed name" : "Model name"} error={nameError} required>
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder={newType === "model" ? "stg_products" : newType === "seed" ? "country_codes" : "cents"} invalid={!!nameError} maxLength={63} disabled={!canEdit} aria-label="Name" autoFocus />
          </Field>
          <Field label="Folder"><Select value={folder} onChange={setFolder} options={folders} className="w-56" aria-label="Folder" disabled={!canEdit} /></Field>
          {model && <Field label="Materialized as"><Select value={materialization} onChange={setMaterialization} options={MATERIALIZATIONS} className="w-40" aria-label="Materialization" disabled={!canEdit || touched} /></Field>}
          {model && <Field label="Start from"><Select value={from} onChange={setFrom} options={fromOptions} className="w-64" aria-label="Start from" disabled={!canEdit || touched} /></Field>}
          {model && touched && <div className="self-end pb-1 text-[12px] text-[var(--muted)]">These choose the starting SQL. Now that you edited it, change the config line in the SQL instead.</div>}
          <div className="mono self-end pb-1 text-[12px] text-[var(--muted)]">{name ? path : ""}</div>
        </div>
      )}
      {isSource && (
        <Tabs<"guided" | "yaml"> className="shrink-0 px-4" value={tab} onChange={setTab} tabs={[{ value: "guided", label: "Guided" }, { value: "yaml", label: "YAML" }]} />
      )}

      {showSourceForm ? (
        <div className="min-h-0 flex-1 overflow-auto">
          <SourceForm disabled={!canEdit} onRendered={(r) => { setSource(r); setText(r.content); setCheck(null); setError(null); }} onError={setError} />
          <p className="px-4 pb-4 text-[12px] text-[var(--muted)]">{source ? `Saves to ${source.path}${source.exists ? ", which already declares this source: the tables are added to it" : ""}. Open the YAML tab to edit the text before saving.` : "Choose a schema and tables to see the YAML."}</p>
        </div>
      ) : (
        <div className="min-h-0 flex-1">
          {isSource && !source ? <p className="p-4 text-[var(--muted)]">Choose a schema and tables on the Guided tab first.</p> : (
            <CodeEditor path={`${path || "new"}`} value={draft} readOnly={!canEdit} markers={markers} onSave={() => void saveRef.current()} onChange={(v) => { setText(v); setTouched(true); }} />
          )}
        </div>
      )}

      {check && (
        <div className="max-h-56 shrink-0 overflow-auto border-t border-[var(--divider)] px-4 py-2" role="region" aria-label="Validation result">
          {check.ok ? (
            <div className="flex items-center gap-2 text-[var(--ok)]"><CircleCheck size={16} /> No problems found{check.compiled ? ". dbt compiled the model and the warehouse accepted its SQL." : "."}</div>
          ) : check.issues.map((i, n) => (
            <div key={n} className="mb-2">
              <div className="mb-0.5 flex items-center gap-2 text-[12px] text-[var(--muted)]"><Badge tone="err">{i.stage}</Badge><span className="mono">{i.path}{i.line ? `:${i.line}` : ""}</span></div>
              <pre className="mono whitespace-pre-wrap text-[12px] text-[var(--err)]">{i.message}</pre>
            </div>
          ))}
          {check.compiled && <details className="mt-1"><summary className="cursor-pointer text-[12px] text-[var(--muted)]">Compiled SQL</summary><pre className="mono mt-1 whitespace-pre-wrap text-[12px]">{check.compiled}</pre></details>}
        </div>
      )}

      {asking === "delete" && loaded && <DeleteDialog file={loaded} onClose={() => setAsking(null)} onDeleted={() => { setAsking(null); onDeleted(loaded.path); }} />}
    </div>
  );
}

function DeleteDialog({ file, onClose, onDeleted }: { file: FileRead; onClose: () => void; onDeleted: () => void }) {
  const [impact, setImpact] = useState<Impact | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api<Impact>(`/api/dbt/files/impact?path=${encodeURIComponent(file.path)}`, { quiet: true }).then(setImpact).catch((e: Error) => setError(e.message));
  }, [file.path]);
  const dependants = impact?.dependants ?? [];
  async function remove() {
    setBusy(true);
    try {
      await api(`/api/dbt/files?path=${encodeURIComponent(file.path)}&etag=${file.etag}&confirm_dependants=${dependants.length > 0}`, { method: "DELETE", quiet: true });
      toast.success(`Deleted ${file.path}`);
      onDeleted();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); setBusy(false); }
  }
  return (
    <Dialog title="Delete file" width={520} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" loading={busy} disabled={!impact && !error} onClick={() => void remove()}>{dependants.length ? "Delete anyway" : "Delete"}</Button></>}>
      <p>Delete <span className="mono">{file.path}</span>? This cannot be undone from here.</p>
      {(impact?.removes.length ?? 0) > 0 && <p className="mt-2 text-[var(--muted)]">It defines: {impact!.removes.map((r) => `${r.resource_type} ${r.name}`).join(", ")}.</p>}
      {dependants.length > 0 && (
        <div role="alert" className="mt-3 rounded-lg border border-[var(--warn)] px-3 py-2">
          <p className="font-medium">{dependants.length === 1 ? "1 resource depends" : `${dependants.length} resources depend`} on it and will stop working:</p>
          <ul className="mono mt-1 max-h-40 list-disc overflow-auto pl-5 text-[12px]">{dependants.map((d) => <li key={d.unique_id}>{d.resource_type} {d.name}{d.path ? ` (${d.path})` : ""}</li>)}</ul>
        </div>
      )}
      {!impact && !error && <Skeleton className="mt-3 h-4 w-48" />}
      {error && <p role="alert" className="mt-3 text-[var(--err)]">{error}</p>}
    </Dialog>
  );
}
