// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState, type Dispatch, type MutableRefObject, type SetStateAction } from "react";
import type { AutosaveState } from "../useAutosave";
import { API, ApiError, api, responseError } from "@/app/lib";
import { copyText, toast } from "@/components/shell";
import type { OpenNode } from "../NodeChrome";
import type { CellLanguage, CellOutput, NotebookCell, NotebookComment, NotebookContent, NotebookWidget, Viz } from "../types";
import { errorMessage } from "../ui";
import { useAutosave } from "../useAutosave";
import { failureStatus } from "../privacy";
import type { CellEditorHandle } from "./CellEditor";
import type { LiveOutput } from "./CellOutput";
import type { RunStatus } from "./CellView";
import { newCell, resolveCell } from "./lang";

type KernelInfo = { running: boolean; busy: boolean; started_at: number | null; executions: number; /** False when the kernel runs without a sandbox; absent while no kernel runs. */ sandboxed?: boolean };
type KernelEvent =
  | { event: "stdout"; text: string }
  | { event: "stderr"; text: string }
  | { event: "display"; item: CellOutput["items"][number] }
  | { event: "started" }
  | { event: "done"; result: CellOutput["items"][number] | null; error: CellOutput["error"]; duration_ms: number; kernel?: KernelInfo; /** %pip or restartPython() restarted Python, so every variable is gone. */ restarted?: boolean;
      widget_defs: Omit<NotebookWidget, "value">[]; widgets_removed: string[] };

type RunState = { status: RunStatus; startedAt: number | null };

export interface Notebook {
  node: OpenNode | null;
  setNode: Dispatch<SetStateAction<OpenNode | null>>;
  content: NotebookContent | null;
  contentRef: MutableRefObject<NotebookContent | null>;
  loadError: string | null;
  /** HTTP status of the failed load: 403 no access, 404 gone. */
  loadStatus: number | null;
  kernel: KernelInfo | null;
  /** Counts the runs that restarted Python (%pip), so the variables panel can reload. */
  restarts: number;
  runs: Record<string, RunState>;
  live: Record<string, LiveOutput>;
  activeId: string | null;
  setActiveId: (id: string | null) => void;
  selected: ReadonlySet<string>;
  setSelected: (ids: ReadonlySet<string>) => void;
  /** What the signed-in person may do here: CAN_EDIT changes the notebook, CAN_RUN runs cells. */
  canEdit: boolean;
  canRun: boolean;
  /** Set when someone else saved this notebook since it was opened; saving stops until the person picks a side. */
  conflict: string | null;
  resolveConflict: (keep: "theirs" | "mine") => Promise<void>;
  lastEdit: number | null;
  lastRun: string | null;
  autosave: AutosaveState;
  cells: NotebookCell[];
  editors: MutableRefObject<Map<string, CellEditorHandle>>;
  mutate: (fn: (c: NotebookContent) => NotebookContent) => void;
  structural: (fn: (c: NotebookContent) => NotebookContent) => void;
  undo: () => boolean;
  redo: () => boolean;
  replaceContent: (c: NotebookContent, updatedAt?: number) => void;
  patchCell: (cellId: string, patch: Partial<NotebookCell>) => void;
  runSequence: (ids: string[]) => Promise<void>;
  interrupt: () => Promise<void>;
  restartKernel: () => Promise<void>;
  focusCell: (cellId: string, tries?: number) => void;
  ids: () => string[];
  insertCell: (index: number, language: CellLanguage) => string;
  removeCells: (ids: string[]) => void;
  copyCells: (ids: string[]) => void;
  pasteCells: () => void;
  moveCells: (ids: string[], dir: -1 | 1) => void;
  reorder: (cellId: string, beforeId: string | null) => void;
  /** Comments of this notebook, kept apart from its content: anyone who can read it may add one. */
  comments: NotebookComment[];
  addComment: (cellId: string, text: string) => Promise<void>;
  resolveComment: (commentId: string, resolved: boolean) => Promise<void>;
  deleteComment: (commentId: string) => Promise<void>;
  setViews: (cellId: string, views: Viz[]) => void;
  flush: () => Promise<void>;
  canUndo: () => boolean;
  canRedo: () => boolean;
  canPaste: () => boolean;
}

const HISTORY_LIMIT = 60;
let cellClipboard: NotebookCell[] = [];

function failure(message: string, ran_at: number): CellOutput {
  return { ran_at, duration_ms: Date.now() - ran_at, stdout: "", stderr: "", items: [], error: { ename: "Error", evalue: message, traceback: message } };
}

/** All state and behavior of an open notebook: content, selection, runs, undo and autosave. */
export function useNotebook(id: string): Notebook {
  const [node, setNode] = useState<OpenNode | null>(null);
  const [content, setContent] = useState<NotebookContent | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadStatus, setLoadStatus] = useState<number | null>(null);
  const [kernel, setKernel] = useState<KernelInfo | null>(null);
  const [restarts, setRestarts] = useState(0);
  const [runs, setRuns] = useState<Record<string, RunState>>({});
  const [live, setLive] = useState<Record<string, LiveOutput>>({});
  const [activeId, setActiveId] = useState<string | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [lastEdit, setLastEdit] = useState<number | null>(null);
  const [lastRun, setLastRun] = useState<string | null>(null);
  const [clipboardSize, setClipboardSize] = useState(cellClipboard.length); // the clipboard itself is shared by every notebook; this makes Paste enable right after a copy
  const contentRef = useRef<NotebookContent | null>(null);
  const cancelRun = useRef(false);
  const inflight = useRef(new Set<string>());
  const past = useRef<NotebookContent[]>([]);
  const future = useRef<NotebookContent[]>([]);
  const editors = useRef(new Map<string, CellEditorHandle>());

  const [access, setAccess] = useState({ can_edit: true, can_run: true });
  const [conflict, setConflict] = useState<string | null>(null);
  const [comments, setComments] = useState<NotebookComment[]>([]);
  const baseRef = useRef<number | null>(null); // the modified time this editor last saw, sent with every save
  const editableRef = useRef(true);
  const runnableRef = useRef(true);

  const autosave = useAutosave(async () => {
    if (!contentRef.current || !editableRef.current) return;
    try {
      const saved = await api<{ updated_at: number }>(`/api/workspace/nodes/${id}/content`, { method: "PUT", body: JSON.stringify({ content: contentRef.current, base_updated_at: baseRef.current }), quiet: true });
      baseRef.current = saved.updated_at;
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setConflict(errorMessage(e));
      throw e;
    }
  });
  const { touch, flush, discard } = autosave;

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const n = await api<OpenNode & { content: NotebookContent }>(`/api/workspace/nodes/${id}`);
        if (n.kind !== "notebook") throw new Error("This item is not a notebook");
        const k = await api<KernelInfo>(`/api/workspace/notebooks/${id}/kernel`);
        const cm = await api<{ comments: NotebookComment[] }>(`/api/workspace/notebooks/${id}/comments`);
        if (!alive) return;
        setComments(cm.comments);
        contentRef.current = n.content;
        baseRef.current = n.updated_at;
        const mine = (n as OpenNode & { access?: { can_edit: boolean; can_run: boolean } }).access ?? { can_edit: true, can_run: true };
        editableRef.current = mine.can_edit;
        runnableRef.current = mine.can_run;
        setAccess(mine);
        setNode(n);
        setContent(n.content);
        setKernel(k);
        setLastEdit(n.updated_at);
        setActiveId(n.content.cells[0]?.id ?? null);
      } catch (e) {
        if (alive) { setLoadError(errorMessage(e)); setLoadStatus(failureStatus(e)); }
      }
    })();
    return () => { alive = false; };
  }, [id]);

  // A run started before a reload keeps going in the kernel but its output stream is gone: follow the kernel until it is idle, and say so.
  const orphanBusy = kernel?.busy === true && Object.keys(runs).length === 0;
  useEffect(() => {
    if (!orphanBusy) return;
    const t = setInterval(() => {
      api<KernelInfo>(`/api/workspace/notebooks/${id}/kernel`, { quiet: true }).then((k) => {
        setKernel(k);
        if (!k.busy) toast.info("A run that started before the page was reloaded has finished. Its output was not kept, so run the cell again to see it.");
      }).catch(() => undefined);
    }, 2000);
    return () => clearInterval(t);
  }, [orphanBusy, id]);

  const commit = useCallback((next: NotebookContent) => {
    contentRef.current = next;
    setContent(next);
    setLastEdit(Date.now());
    if (editableRef.current) touch(); // someone who may only run or read keeps their edits and run output on screen, never saved
  }, [touch]);

  /** Edit without an undo step (typing, output updates). */
  const mutate = useCallback((fn: (c: NotebookContent) => NotebookContent) => {
    if (contentRef.current) commit(fn(contentRef.current));
  }, [commit]);

  /** Structural edit: cells added, removed, moved or retyped. Undoable. */
  const structural = useCallback((fn: (c: NotebookContent) => NotebookContent) => {
    const before = contentRef.current;
    if (!before) return;
    if (!editableRef.current) { toast.info("You can only read this notebook. Ask its owner for the Can edit permission to change it."); return; }
    past.current = [...past.current.slice(-(HISTORY_LIMIT - 1)), before];
    future.current = [];
    commit(fn(before));
  }, [commit]);

  const undo = useCallback(() => {
    const prev = past.current.pop();
    if (!prev || !contentRef.current) return false;
    future.current.push(contentRef.current);
    commit(prev);
    return true;
  }, [commit]);

  const redo = useCallback(() => {
    const next = future.current.pop();
    if (!next || !contentRef.current) return false;
    past.current.push(contentRef.current);
    commit(next);
    return true;
  }, [commit]);

  const replaceContent = useCallback((c: NotebookContent, updatedAt?: number) => {
    contentRef.current = c;
    if (updatedAt !== undefined) baseRef.current = updatedAt;
    setContent(c);
    setLastEdit(Date.now());
    past.current = [];
    future.current = [];
  }, []);

  const resolveConflict = useCallback(async (keep: "theirs" | "mine") => {
    try {
      const n = await api<OpenNode & { content: NotebookContent }>(`/api/workspace/nodes/${id}`);
      baseRef.current = n.updated_at;
      if (keep === "theirs") {
        replaceContent(n.content);
        setNode(n);
        setLastEdit(n.updated_at);
        discard();
      } else {
        touch();
      }
      setConflict(null);
    } catch (e) { toast.error(e); }
  }, [id, replaceContent, discard, touch]);

  const patchCell = useCallback((cellId: string, patch: Partial<NotebookCell>) =>
    mutate((c) => ({ ...c, cells: c.cells.map((x) => (x.id === cellId ? { ...x, ...patch } : x)) })), [mutate]);

  const setRun = (cellId: string, state: RunState | null) =>
    setRuns((r) => { const n = { ...r }; if (state) n[cellId] = state; else delete n[cellId]; return n; });

  const mergeWidgets = useCallback((defs: Omit<NotebookWidget, "value">[], removed: string[]) => {
    if (defs.length === 0 && removed.length === 0) return;
    mutate((c) => {
      let widgets = (c.widgets ?? []).filter((w) => !removed.includes(w.name));
      for (const d of defs) {
        const existing = widgets.find((w) => w.name === d.name);
        widgets = existing ? widgets.map((w) => (w.name === d.name ? { ...w, ...d, value: w.choices && d.choices && !d.choices.includes(w.value) ? d.default : w.value } : w))
          : [...widgets, { ...d, value: d.default }];
      }
      return { ...c, widgets };
    });
  }, [mutate]);

  const runCell = useCallback(async (cellId: string): Promise<boolean> => {
    const cell = contentRef.current?.cells.find((c) => c.id === cellId);
    if (!cell) return true;
    if (!runnableRef.current) { toast.info("You can only read this notebook. Ask its owner for the Can run permission to run it."); return false; }
    const { language, code } = resolveCell(cell);
    if (language === "markdown" || !code.trim() || cell.skip) return true;
    if (inflight.current.has(cellId)) return true; // a second click while the cell is queued or running must not run it twice
    inflight.current.add(cellId);
    const ran_at = Date.now();
    setRun(cellId, { status: "queued", startedAt: null }); // "running" once the kernel reports it has started the cell
    setLive((l) => ({ ...l, [cellId]: { stdout: "", stderr: "", items: [] } }));
    let output: CellOutput;
    try {
      const res = await fetch(`${API}/api/workspace/notebooks/${id}/run`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ op: language === "sql" ? "sql" : "python", code, widgets: contentRef.current?.widgets ?? [] }),
      });
      if (!res.ok) throw await responseError(res);
      if (!res.body) throw new Error("The server sent no output stream.");
      const acc: CellOutput = { ran_at, duration_ms: 0, stdout: "", stderr: "", items: [], error: null };
      const apply = (ev: KernelEvent) => {
        if (ev.event === "started") { setRun(cellId, { status: "running", startedAt: Date.now() }); return; }
        if (ev.event === "stdout") acc.stdout += ev.text;
        else if (ev.event === "stderr") acc.stderr += ev.text;
        else if (ev.event === "display") acc.items = [...acc.items, ev.item];
        else {
          if (ev.result) acc.items = [...acc.items, ev.result];
          acc.error = ev.error;
          if (ev.restarted) { acc.restarted = true; setRestarts((n) => n + 1); }
          acc.duration_ms = ev.duration_ms || Date.now() - ran_at;
          if (ev.kernel) setKernel(ev.kernel);
          mergeWidgets(ev.widget_defs, ev.widgets_removed);
          return;
        }
        setLive((l) => ({ ...l, [cellId]: { stdout: acc.stdout, stderr: acc.stderr, items: acc.items } }));
      };
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) if (line.trim()) apply(JSON.parse(line) as KernelEvent);
      }
      if (buffer.trim()) apply(JSON.parse(buffer) as KernelEvent);
      if (acc.duration_ms === 0) throw new Error("The kernel connection closed before the cell finished");
      output = acc;
    } catch (e) {
      output = failure(errorMessage(e), ran_at);
    }
    inflight.current.delete(cellId);
    setRun(cellId, null);
    setLive((l) => { const n = { ...l }; delete n[cellId]; return n; });
    setLastRun(cellId);
    mutate((c) => ({ ...c, cells: c.cells.map((x) => (x.id === cellId
      ? { ...x, output, views: x.views?.filter((v) => output.items[v.table]?.type === "table") } : x)) }));
    return output.error === null;
  }, [id, mutate, mergeWidgets]);

  const runSequence = useCallback(async (ids: string[]) => {
    cancelRun.current = false;
    const runnable = ids.filter((cid) => {
      const cell = contentRef.current?.cells.find((c) => c.id === cid);
      return cell && !cell.skip && !inflight.current.has(cid) && resolveCell(cell).language !== "markdown" && resolveCell(cell).code.trim();
    });
    setRuns((r) => { const n = { ...r }; for (const cid of runnable) n[cid] ??= { status: "queued", startedAt: null }; return n; });
    for (const cid of runnable) {
      if (cancelRun.current) break;
      if (!(await runCell(cid))) break;
    }
    setRuns((r) => { const n = { ...r }; for (const cid of runnable) if (n[cid]?.status === "queued") delete n[cid]; return n; });
  }, [runCell]);

  const interrupt = useCallback(async () => {
    cancelRun.current = true;
    try { await api(`/api/workspace/notebooks/${id}/kernel/interrupt`, { method: "POST" }); toast.info("Interrupt sent"); } catch (e) { toast.error(e); }
  }, [id]);

  const restartKernel = useCallback(async () => {
    try {
      setKernel(await api<KernelInfo>(`/api/workspace/notebooks/${id}/kernel/restart`, { method: "POST" }));
      toast.success("Python kernel restarted");
    } catch (e) { toast.error(e); }
  }, [id]);

  const focusCell = useCallback((cellId: string, tries = 30) => {
    const ed = editors.current.get(cellId);
    if (ed) { ed.focus(); return; }
    const wrapper = document.querySelector<HTMLElement>(`[data-cell="${cellId}"]`);
    if (wrapper && tries < 28) { wrapper.focus(); return; }
    if (tries > 0) requestAnimationFrame(() => focusCell(cellId, tries - 1));
  }, []);

  const cells = content?.cells ?? [];
  const ids = useCallback((): string[] => {
    const all = contentRef.current?.cells ?? [];
    const pick = selected.size > 0 ? all.filter((c) => selected.has(c.id)) : all.filter((c) => c.id === activeId);
    return pick.map((c) => c.id);
  }, [selected, activeId]);

  const insertCell = useCallback((index: number, language: CellLanguage) => {
    const cell = newCell(language);
    structural((c) => ({ ...c, cells: [...c.cells.slice(0, index), cell, ...c.cells.slice(index)] }));
    setActiveId(cell.id);
    setSelected(new Set());
    focusCell(cell.id);
    return cell.id;
  }, [structural, focusCell]);

  const removeCells = useCallback((remove: string[]) => {
    if (remove.length === 0) return;
    const all = contentRef.current?.cells ?? [];
    const firstIdx = all.findIndex((c) => remove.includes(c.id));
    structural((c) => {
      const rest = c.cells.filter((x) => !remove.includes(x.id));
      return { ...c, cells: rest.length > 0 ? rest : [newCell(c.language)] };
    });
    const after = (contentRef.current?.cells ?? [])[Math.min(firstIdx, (contentRef.current?.cells.length ?? 1) - 1)];
    setActiveId(after?.id ?? null);
    setSelected(new Set());
    if (after) requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-cell="${after.id}"]`)?.focus());
  }, [structural]);

  const copyCells = useCallback((copy: string[]) => {
    const all = contentRef.current?.cells ?? [];
    cellClipboard = all.filter((c) => copy.includes(c.id)).map((c) => ({ ...c, output: null }));
    copyText(cellClipboard.map((c) => c.source).join("\n\n"), cellClipboard.length === 1 ? "Cell" : `${cellClipboard.length} cells`);
    setClipboardSize(cellClipboard.length);
  }, []);

  const pasteCells = useCallback(() => {
    if (cellClipboard.length === 0) return;
    const all = contentRef.current?.cells ?? [];
    const at = activeId ? all.findIndex((c) => c.id === activeId) + 1 : all.length;
    const fresh = cellClipboard.map((c) => ({ ...c, id: crypto.randomUUID().slice(0, 8) }));
    structural((c) => ({ ...c, cells: [...c.cells.slice(0, at), ...fresh, ...c.cells.slice(at)] }));
    setActiveId(fresh[0].id);
    setSelected(new Set());
  }, [structural, activeId]);

  const moveCells = useCallback((move: string[], dir: -1 | 1) => {
    structural((c) => {
      const next = [...c.cells];
      const order = dir === -1 ? next.map((x, i) => i) : next.map((x, i) => i).reverse();
      for (const i of order) {
        if (!move.includes(next[i].id)) continue;
        const j = i + dir;
        if (j < 0 || j >= next.length || move.includes(next[j].id)) continue;
        [next[i], next[j]] = [next[j], next[i]];
      }
      return { ...c, cells: next };
    });
  }, [structural]);

  const reorder = useCallback((cellId: string, beforeId: string | null) => {
    structural((c) => {
      const cell = c.cells.find((x) => x.id === cellId);
      if (!cell || cellId === beforeId) return c;
      const rest = c.cells.filter((x) => x.id !== cellId);
      const at = beforeId ? rest.findIndex((x) => x.id === beforeId) : rest.length;
      return { ...c, cells: [...rest.slice(0, at), cell, ...rest.slice(at)] };
    });
  }, [structural]);

  const addComment = useCallback(async (cellId: string, text: string) => {
    try {
      const made = await api<NotebookComment>(`/api/workspace/notebooks/${id}/comments`, { method: "POST", body: JSON.stringify({ cell_id: cellId, text }) });
      setComments((all) => [...all, made]);
    } catch (e) { toast.error(e); }
  }, [id]);

  const resolveComment = useCallback(async (commentId: string, resolved: boolean) => {
    try {
      const next = await api<NotebookComment>(`/api/workspace/notebooks/${id}/comments/${commentId}/resolve`, { method: "POST", body: JSON.stringify({ resolved }) });
      setComments((all) => all.map((m) => (m.id === commentId ? next : m)));
    } catch (e) { toast.error(e); }
  }, [id]);

  const deleteComment = useCallback(async (commentId: string) => {
    try {
      await api(`/api/workspace/notebooks/${id}/comments/${commentId}`, { method: "DELETE" });
      setComments((all) => all.filter((m) => m.id !== commentId));
    } catch (e) { toast.error(e); }
  }, [id]);

  const setViews = useCallback((cellId: string, views: Viz[]) => patchCell(cellId, { views }), [patchCell]);

  return {
    node, setNode, content, contentRef, loadError, loadStatus, kernel, restarts, runs, live, activeId, setActiveId, selected, setSelected,
    canEdit: access.can_edit, canRun: access.can_run, conflict, resolveConflict, lastEdit, lastRun, autosave, cells, editors, mutate, structural, undo, redo, replaceContent, patchCell, runSequence, interrupt, restartKernel,
    focusCell, ids, insertCell, removeCells, copyCells, pasteCells, moveCells, reorder, comments, addComment, resolveComment, deleteComment, setViews, flush,
    canUndo: () => past.current.length > 0, canRedo: () => future.current.length > 0, canPaste: () => clipboardSize > 0,
  };
}
