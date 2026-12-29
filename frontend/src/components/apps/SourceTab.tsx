// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { api } from "@/app/lib";
import { FileCode2, FileText, Plus, Trash2 } from "lucide-react";
import { Button, Dialog, EmptyState, IconButton, Input, Skeleton, Spinner, cx, toast } from "@/components/shell";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import { BUILD_APPS_REASON, useCanBuildApps, usePolled } from "./hooks";
import { KIND_LABEL, isActive, type AppFile, type AppInfo } from "./types";

// Monaco needs the browser, so it loads on demand.
const CodeEditor = dynamic(() => import("./CodeEditor"), {
  ssr: false,
  loading: () => <div role="status" className="grid h-full place-items-center text-[var(--muted)]"><Skeleton className="h-4 w-48" /></div>,
});

const without = <T,>(rec: Record<string, T>, key: string): Record<string, T> => Object.fromEntries(Object.entries(rec).filter(([k]) => k !== key));

const fileUrl = (id: string, path: string) => `/api/apps/${id}/files/${path.split("/").map(encodeURIComponent).join("/")}`;

/** The server rule for a file path: up to 5 parts of letters, digits, dash, underscore and dot, none starting with a dot. */
function pathProblem(path: string): string | null {
  if (!path) return null;
  const parts = path.split("/");
  if (parts.length > 5) return "A path can have at most 5 parts, for example pages/reports/q1.py.";
  if (parts.some((p) => !/^[A-Za-z0-9_\-.]+$/.test(p) || p.startsWith("."))) return "Use letters, digits, dashes, underscores and dots, with no leading dot, no spaces and no empty folder names.";
  return null;
}

export function SourceTab({ app, onRestart }: { app: AppInfo; onRestart?: () => void }) {
  const canBuild = useCanBuildApps();
  const files = usePolled<{ items: AppFile[] }>(`/api/apps/${app.id}/files`, 5000);
  const list = files.data?.items;
  const [chosen, setChosen] = useState<string | null>(null);
  // Until the user picks a file: app.py, the entry point of every template, or else the first file of a repository.
  const selected = chosen ?? (list ? (list.some((f) => f.path === "app.py") ? "app.py" : list[0]?.path ?? null) : null);
  const [saved, setSaved] = useState<Record<string, string>>({}); // last content known to be on disk
  const [drafts, setDrafts] = useState<Record<string, string>>({}); // unsaved edits
  const [loadError, setLoadError] = useState<{ path: string; message: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [adding, setAdding] = useState(false);
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);
  const busy = useRef(false); // state is stale within one event tick, so a double click needs its own guard

  const loaded = selected !== null && selected in saved;
  useEffect(() => {
    if (selected === null || loaded) return;
    let cancelled = false;
    const path = selected;
    api<{ content: string }>(fileUrl(app.id, selected))
      .then((r) => { if (!cancelled) setSaved((s) => ({ ...s, [selected]: r.content })); })
      .catch((e) => { if (!cancelled) setLoadError({ path, message: errorMessage(e) }); });
    return () => { cancelled = true; };
  }, [app.id, selected, loaded]);
  const loadProblem = loadError !== null && loadError.path === selected ? loadError.message : null; // moving to another file drops the message

  const content = selected === null ? "" : drafts[selected] ?? saved[selected] ?? "";
  const dirty = (path: string) => path in drafts && drafts[path] !== saved[path];

  const save = useCallback(async () => {
    if (selected === null || !(selected in saved) || busy.current) return;
    const text = drafts[selected] ?? saved[selected];
    busy.current = true;
    setSaving(true);
    try {
      await api(fileUrl(app.id, selected), { method: "PUT", body: JSON.stringify({ content: text }) });
      setSaved((s) => ({ ...s, [selected]: text }));
      setDrafts((d) => without(d, selected));
      files.reload();
      if (!isActive(app)) toast.success(`Saved ${selected}`);
      else if (app.kind === "streamlit") toast.success(`Saved ${selected}`, { description: "Streamlit reloads the app on its own, check the Preview on the Overview tab." });
      else toast.success(`Saved ${selected}`, { description: `${KIND_LABEL[app.kind]} apps load code when they start, so restart the app to apply the change.`, action: onRestart ? { label: "Restart app", onClick: onRestart } : undefined });
    } catch (e) {
      toast.error(e);
    } finally {
      busy.current = false;
      setSaving(false);
    }
  }, [app, selected, saved, drafts, files, onRestart]);

  const newNameProblem = pathProblem(newName.trim());

  async function addFile() {
    const name = newName.trim();
    if (!name || newNameProblem || creating) return;
    setCreating(true);
    try {
      await api(fileUrl(app.id, name), { method: "PUT", body: JSON.stringify({ content: "" }) });
      setSaved((s) => ({ ...s, [name]: "" }));
      setChosen(name);
      setAdding(false);
      setNewName("");
      files.reload();
      toast.success(`Created ${name}`);
    } catch (e) {
      toast.error(e);
    } finally {
      setCreating(false);
    }
  }

  async function removeFile(path: string) {
    try {
      await api(fileUrl(app.id, path), { method: "DELETE" });
      setSaved((s) => without(s, path));
      setDrafts((d) => without(d, path));
      if (selected === path) setChosen(null);
      files.reload();
      toast.success(`Deleted ${path}`);
    } catch (e) {
      toast.error(e);
    }
  }

  return (
    <div>
      <div className="mb-3"><ErrorBanner message={files.error} /></div>
      <div className="flex h-[calc(100vh-340px)] min-h-[440px] overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
        <aside className="flex w-[240px] shrink-0 flex-col border-r border-[var(--divider)] bg-[var(--surface-1)]">
          <div className="flex items-center justify-between border-b border-[var(--divider)] px-3 py-2">
            <span className="text-[12px] font-semibold uppercase tracking-[0.06em] text-[var(--muted)]">Files</span>
            <IconButton size="sm" icon={<Plus />} label={canBuild ? "New file" : BUILD_APPS_REASON} disabled={!canBuild} onClick={() => { setAdding(true); setNewName(""); }} />
          </div>
          <ul className="min-h-0 flex-1 overflow-auto py-1">
            {!list && !files.error && [0, 1, 2].map((i) => <li key={i} className="px-3 py-2"><Skeleton className="h-3.5 w-3/4" /></li>)}
            {(list ?? []).map((f) => (
              <li key={f.path} className={cx("group relative flex items-center", selected === f.path ? "bg-[var(--nav-active)] before:absolute before:inset-y-1 before:left-0 before:w-0.5 before:rounded-full before:bg-[var(--accent)]" : "hover:bg-[var(--hover)]")}>
                <button type="button" onClick={() => setChosen(f.path)} className="flex min-w-0 flex-1 items-center gap-2 px-3 py-1.5 text-left" title={f.path}>
                  {f.path.endsWith(".py") ? <FileCode2 size={14} className="shrink-0 text-[var(--accent-3)]" /> : <FileText size={14} className="shrink-0 text-[var(--muted)]" />}
                  <span className="truncate">{f.path}</span>
                  {dirty(f.path) && <span title="Unsaved changes" className="size-1.5 shrink-0 rounded-full bg-[var(--accent)] shadow-[0_0_6px_var(--accent)]" />}
                </button>
                {f.path !== "app.py" && (
                  <span className="pr-1 opacity-0 focus-within:opacity-100 group-hover:opacity-100"><IconButton size="sm" icon={<Trash2 />} label={canBuild ? `Delete ${f.path}` : BUILD_APPS_REASON} disabled={!canBuild} onClick={() => removeFile(f.path)} /></span>
                )}
              </li>
            ))}
          </ul>
        </aside>

        <section className="flex min-w-0 flex-1 flex-col">
          <div className="flex items-center gap-3 border-b border-[var(--divider)] px-4 py-2">
            <span className="mono truncate">{selected ?? "No file"}</span>
            <span className="text-[var(--muted)]">
              {saving ? "Saving..." : selected !== null && dirty(selected) ? "Unsaved changes" : ""}
            </span>
            <div className="ml-auto flex items-center gap-2">
              <span className="hidden text-xs text-[var(--muted)] lg:inline">Ctrl+S or Cmd+S to save</span>
              <Button variant="primary" onClick={save} disabled={saving || !loaded || selected === null || !dirty(selected) || !canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Save</Button>
            </div>
          </div>
          <div className="min-h-0 flex-1">
            {loadProblem && <div className="p-4"><ErrorBanner message={loadProblem} /></div>}
            {!loadProblem && selected === null && list && (
              <EmptyState compact art="folder" title="This app has no source files" description="Create app.py to give it an entry point."
                action={canBuild ? <Button variant="primary" icon={<Plus />} onClick={() => { setAdding(true); setNewName("app.py"); }}>New file</Button> : undefined} />
            )}
            {!loadProblem && selected !== null && !loaded && <div role="status" className="flex h-full items-center justify-center gap-2 text-[var(--muted)]"><Spinner />Loading file...</div>}
            {!loadProblem && selected !== null && loaded && (
              <CodeEditor path={`${app.id}/${selected}`} value={content} onSave={save} readOnly={!canBuild}
                onChange={(v) => setDrafts((d) => ({ ...d, [selected]: v }))} />
            )}
          </div>
        </section>
      </div>

      {adding && (
        <Dialog title="New file" onClose={() => setAdding(false)} footer={(
          <>
            <Button onClick={() => setAdding(false)} disabled={creating}>Cancel</Button>
            <Button variant="primary" onClick={addFile} disabled={!newName.trim() || !!newNameProblem} loading={creating}>Create</Button>
          </>
        )}>
          <Input autoFocus value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="helpers.py or pages/about.py" aria-label="File path" invalid={!!newNameProblem}
            onKeyDown={(e) => { if (e.key === "Enter") void addFile(); }} wrapperClassName="w-full" />
          {newNameProblem && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">{newNameProblem}</p>}
        </Dialog>
      )}
    </div>
  );
}
