// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { ChevronDown, ChevronRight, Clock, Command as CommandIcon, FolderClosed, History, Info, ListTree, MoveHorizontal, NotebookText, Play, Plus, Settings2, Share2, SquareFunction, Square, Star, X, Database, MessageSquare } from "lucide-react";
import { api } from "@/app/lib";
import { setCompletionSources } from "./notebook/CellEditor";
import CellView, { type CellActions } from "./notebook/CellView";
import { NotebookPaletteContext } from "./notebook/VizChart";
import { NotebookEditableContext } from "./notebook/fullscreen";
import { CatalogPanel, CommentsPanel, FilesPanel, InfoPanel, ParametersPanel, TocPanel, VariablesPanel, VersionsPanel, WidgetBar } from "./notebook/Panels";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { CommandPalette, FindBar, MoveDialog, RenameDialog, ScheduleDialog, ShortcutsDialog, WidgetDialog, type PaletteAction } from "./notebook/Dialogs";
import { formatSql } from "./notebook/formatSql";
import { MOD, ALT, relativeTime, resolveCell } from "./notebook/lang";
import { useNotebook } from "./notebook/useNotebook";
import type { AssistMode } from "@/components/ai/vyx/notebook/api";
import { contextCells } from "@/components/ai/vyx/notebook/context";
import { assistCell } from "@/components/ai/vyx/notebook/useCellAssistant";
import { useNotebookEngine } from "@/components/ai/vyx/notebook/useNotebookEngine";
import { Badge, Button, IconButton, IconTile, Menu, Spinner, StatusDot, Tooltip, copyText, cx, hueBg, hueColor, hueLine, toast, type Hue, type MenuEntry } from "@/components/shell";
import { useCatalog } from "@/components/sql/useCatalog";
import { useCapabilities } from "@/components/shell/useCapabilities";
import { EXPORT_FORMATS, downloadNode, restoreNode, trashNode } from "./BrowserShared";
import { ItemUnavailable } from "./privacy";
import { ImportDialog } from "./NotebookIo";
import NotebookGitControl from "@/components/git/NotebookGitControl";
import { UnsandboxedNote } from "./notebook/UnsandboxedNote";
import NotebookSkeleton from "./notebook/NotebookSkeleton";
import type { CellLanguage, NotebookWidget, WsNode } from "./types";

type LeftPanel = "toc" | "files" | "catalog";
type RightPanel = "versions" | "variables" | "params" | "info" | "comments";
type Dialog = "share" | "schedule" | "shortcuts" | "palette" | "move" | "rename" | "import" | { widget: NotebookWidget | null };

function usePref<T>(key: string, init: T): [T, (v: T) => void] {
  const [value, setValue] = useState<T>(() => {
    try { const raw = localStorage.getItem(`nb-${key}`); return raw === null ? init : (JSON.parse(raw) as T); } catch { return init; }
  });
  const set = useCallback((v: T) => { setValue(v); try { localStorage.setItem(`nb-${key}`, JSON.stringify(v)); } catch { /* preference lasts for this tab only */ } }, [key]);
  return [value, set];
}

type RailItem<K extends string> = { key: K; label: string; icon: typeof ListTree; hue: Hue };
const LEFT_ICONS: RailItem<LeftPanel>[] = [
  { key: "toc", label: "Table of contents", icon: ListTree, hue: "blue" },
  { key: "files", label: "Workspace", icon: FolderClosed, hue: "amber" },
  { key: "catalog", label: "Catalog", icon: Database, hue: "cyan" },
];
const RIGHT_ICONS: RailItem<RightPanel>[] = [
  { key: "versions", label: "Version history", icon: History, hue: "violet" },
  { key: "variables", label: "Variables", icon: SquareFunction, hue: "emerald" },
  { key: "params", label: "Parameters", icon: Settings2, hue: "amber" },
  { key: "info", label: "Notebook info", icon: Info, hue: "blue" },
];

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export default function NotebookEditor({ id }: { id: string }) {
  const router = useRouter();
  const nb = useNotebook(id);
  const { node, content, cells, activeId, selected, runs } = nb;
  const [left, setLeft] = useState<LeftPanel | null>(null);
  const [right, setRight] = useState<RightPanel | null>(null);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [find, setFind] = useState<null | { replace: boolean }>(null);
  const [lineNumbers, setLineNumbers] = usePref("line-numbers", false);
  const [wordWrap, setWordWrap] = usePref("word-wrap", true);
  const [fullWidth, setFullWidth] = usePref("full-width", false);
  const [tabSize, setTabSize] = usePref("tab-size", 4);
  const [varNames, setVarNames] = useState<string[]>([]);
  const [now, setNow] = useState(() => Date.now());
  const [dragOver, setDragOver] = useState<string | null>(null);
  const sqlEngine = useNotebookEngine();
  const catalog = useCatalog(sqlEngine, "");
  const varNamesRef = useRef<string[]>([]);

  useEffect(() => { varNamesRef.current = varNames; }, [varNames]);
  useEffect(() => { setCompletionSources(catalog.context, () => varNamesRef.current); }, [catalog.context]);
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 30_000); return () => clearInterval(t); }, []);
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => { if (nb.autosave.status !== "saved") { e.preventDefault(); } };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [nb.autosave.status]);

  const anyRunning = Object.keys(runs).length > 0;
  const defaultLanguage = content?.language ?? "python";
  const allIds = useMemo(() => cells.map((c) => c.id), [cells]);
  const notebookPalette = content?.palette ?? "default";
  const paletteContext = useMemo(() => ({
    palette: notebookPalette,
    setPalette: (id: string) => nb.mutate((c) => ({ ...c, palette: id === "default" ? undefined : id })),
  }), [notebookPalette, nb.mutate]); // eslint-disable-line react-hooks/exhaustive-deps

  const focusWrapper = useCallback((cellId: string) => {
    nb.setActiveId(cellId);
    nb.setSelected(new Set());
    requestAnimationFrame(() => {
      const el = document.querySelector<HTMLElement>(`[data-cell="${cellId}"]`);
      el?.focus({ preventScroll: true });
      el?.scrollIntoView({ block: "nearest" });
    });
  }, [nb]);

  const indexOf = (cellId: string) => allIds.indexOf(cellId);
  const insertAt = (index: number, language?: CellLanguage) => nb.insertCell(Math.max(0, Math.min(index, allIds.length)), language ?? (defaultLanguage === "sql" ? "sql" : "python"));

  const runAndNext = async (cellId: string) => {
    await nb.runSequence([cellId]);
    const i = indexOf(cellId);
    if (i + 1 < allIds.length) focusWrapper(allIds[i + 1]);
    else insertAt(i + 1);
  };

  const formatCell = (cellId: string) => {
    const cell = nb.contentRef.current?.cells.find((c) => c.id === cellId);
    if (!cell) return;
    const r = resolveCell(cell);
    if (r.language !== "sql") { toast.info("Only SQL cells can be formatted"); return; }
    const formatted = formatSql(r.code);
    nb.patchCell(cellId, { source: r.magic ? `${cell.source.trimStart().split(/\s/, 1)[0]}\n${formatted}` : formatted });
  };

  const formatSelected = () => nb.ids().forEach(formatCell);
  const assistActive = (mode?: AssistMode) => {
    if (!activeId || !assistCell(activeId, mode)) toast.info("Select a code cell first");
  };
  const skipSelected = () => {
    const ids = nb.ids();
    const all = (nb.contentRef.current?.cells ?? []).filter((c) => ids.includes(c.id));
    const skip = !all.every((c) => c.skip);
    nb.structural((c) => ({ ...c, cells: c.cells.map((x) => (ids.includes(x.id) ? { ...x, skip } : x)) }));
  };
  const setCollapsedAll = (collapsed: boolean) => nb.mutate((c) => ({ ...c, cells: c.cells.map((x) => ({ ...x, collapsed })) }));
  const clearOutputs = (ids?: string[]) => nb.mutate((c) => ({ ...c, cells: c.cells.map((x) => (!ids || ids.includes(x.id) ? { ...x, output: null } : x)) }));
  const save = async () => { await nb.flush(); toast.success("Notebook saved"); };

  const insertIntoActive = (text: string) => {
    const ed = activeId ? nb.editors.current.get(activeId) : undefined;
    if (!ed) { toast.info("Select a cell to insert into"); return; }
    ed.trigger("catalog", "type", { text });
    ed.focus();
  };

  const goToMatch = (cellId: string, start: number, length: number) => {
    nb.setActiveId(cellId);
    document.querySelector(`[data-cell="${cellId}"]`)?.scrollIntoView({ block: "center" });
    const ed = nb.editors.current.get(cellId);
    const model = ed?.getModel();
    if (!ed || !model) return;
    const a = model.getPositionAt(start), b = model.getPositionAt(start + length);
    const range = { startLineNumber: a.lineNumber, startColumn: a.column, endLineNumber: b.lineNumber, endColumn: b.column };
    ed.setSelection(range);
    ed.revealRangeInCenter(range);
  };

  const replaceAll = (findText: string, replacement: string, caseSensitive: boolean): number => {
    let count = 0;
    const re = new RegExp(escapeRegExp(findText), caseSensitive ? "g" : "gi");
    nb.structural((c) => ({ ...c, cells: c.cells.map((x) => ({ ...x, source: x.source.replace(re, () => { count++; return replacement; }) })) }));
    return count;
  };

  const createNotebook = async () => {
    try {
      const n = await api<WsNode>("/api/workspace/nodes", { method: "POST", body: JSON.stringify({ parent_id: node?.parent_id ?? "home", name: `New Notebook ${new Date().toISOString().slice(0, 19).replace("T", " ")}`, kind: "notebook" }) });
      router.push(`/workspace/notebook/${n.id}`);
      toast.success("Notebook created");
    } catch (e) { toast.error(e); }
  };
  const patchNode = async (body: { name?: string; starred?: boolean }, quiet = false) => {
    const n = await api<WsNode>(`/api/workspace/nodes/${id}`, { method: "PATCH", body: JSON.stringify(body), quiet });
    nb.setNode((cur) => (cur ? { ...cur, ...n } : cur));
    toast.success(body.name !== undefined ? "Notebook renamed" : body.starred ? "Added to favorites" : "Removed from favorites");
  };
  const act = (fn: () => Promise<unknown>) => fn().catch((e) => toast.error(e));
  const toggleStar = () => act(() => patchNode({ starred: !node?.starred }, true));

  const openRight = (key: RightPanel) => setRight((r) => (r === key ? null : key));
  const openLeft = (key: LeftPanel) => setLeft((l) => (l === key ? null : key));
  const sidePanelItems: MenuEntry[] = [
    ...LEFT_ICONS.map((l) => ({ label: l.label, onSelect: () => setLeft(l.key) })),
    ...RIGHT_ICONS.map((r) => ({ label: r.label, onSelect: () => setRight(r.key) })),
    { label: "Comments", onSelect: () => setRight("comments") },
  ];

  const { notebookExport } = useCapabilities();
  const menus: Record<string, MenuEntry[]> = {
    File: [
      { label: "New notebook", onSelect: createNotebook },
      { label: "Import…", onSelect: () => setDialog("import") },
      { type: "separator" },
      { label: node?.starred ? "Remove from favorites" : "Add to favorites", onSelect: toggleStar },
      { label: "Share…", onSelect: () => setDialog("share") },
      { label: "Schedule…", onSelect: () => setDialog("schedule") },
      { label: "Change default cell language…", items: (["python", "sql"] as const).map((l) => ({ label: l === "python" ? "Python" : "SQL", disabled: defaultLanguage === l, onSelect: () => nb.mutate((c) => ({ ...c, language: l })) })) },
      { type: "separator" },
      { label: "Clone…", onSelect: () => act(async () => { const n = await api<WsNode>(`/api/workspace/nodes/${id}/duplicate`, { method: "POST" }); router.push(`/workspace/notebook/${n.id}`); toast.success("Notebook cloned"); }) },
      { label: "Rename…", onSelect: () => setDialog("rename") },
      ...(notebookExport ? [{ label: "Export…", items: EXPORT_FORMATS.map((f) => ({ label: f.label, onSelect: () => act(async () => { await nb.flush(); await downloadNode({ id, kind: "notebook" }, f.format); }) })) }] : []),
      { label: "Move…", onSelect: () => setDialog("move") },
      { label: "Move to trash", danger: true, onSelect: () => act(async () => {
        await nb.flush();
        await trashNode({ id, kind: "notebook" });
        router.push("/workspace");
        toast.success("Moved notebook to trash", { action: { label: "Undo", onClick: () => { restoreNode({ id, kind: "notebook" }).then(() => router.push(`/workspace/notebook/${id}`)).catch((e) => toast.error(e)); } } });
      }) },
    ],
    Edit: [
      { label: "Undo", shortcut: `${MOD}+Z`, disabled: !nb.canUndo(), onSelect: () => nb.undo() },
      { label: "Redo", shortcut: `${MOD}+Shift+Z`, disabled: !nb.canRedo(), onSelect: () => nb.redo() },
      { type: "separator" },
      { label: "Cut cell(s)", shortcut: `${MOD}+X`, onSelect: () => { nb.copyCells(nb.ids()); nb.removeCells(nb.ids()); } },
      { label: "Copy cell(s)", shortcut: `${MOD}+C`, onSelect: () => nb.copyCells(nb.ids()) },
      { label: "Paste cell(s)", shortcut: `${MOD}+V`, disabled: !nb.canPaste(), onSelect: nb.pasteCells },
      { label: "Delete cell(s)", shortcut: "D, D", onSelect: () => nb.removeCells(nb.ids()) },
      { label: "Skip/Unskip cell(s)", shortcut: `${MOD}+/`, onSelect: skipSelected },
      { type: "separator" },
      { label: "Insert cell above", shortcut: "A", onSelect: () => insertAt(Math.max(0, indexOf(activeId ?? "")) ) },
      { label: "Insert cell below", shortcut: "B", onSelect: () => insertAt(indexOf(activeId ?? "") + 1) },
      { label: "Move cell up", shortcut: `Ctrl+${ALT}+Up`, onSelect: () => nb.moveCells(nb.ids(), -1) },
      { label: "Move cell down", shortcut: `Ctrl+${ALT}+Down`, onSelect: () => nb.moveCells(nb.ids(), 1) },
      { label: "Select all cells", shortcut: `${MOD}+A`, onSelect: () => nb.setSelected(new Set(allIds)) },
      { type: "separator" },
      { label: "Format cell(s)", shortcut: `${MOD}+Shift+F`, onSelect: formatSelected },
      { label: "Format notebook", onSelect: () => allIds.forEach(formatCell) },
      { label: "Default indent size…", items: [2, 4, 8].map((n) => ({ label: `${n} spaces${n === tabSize ? " (current)" : ""}`, onSelect: () => setTabSize(n) })) },
      { type: "separator" },
      { label: "Vyx assistant", items: [
        { label: "Generate code", shortcut: `${MOD}+I`, onSelect: () => assistActive() },
        { label: "Explain cell", onSelect: () => assistActive("explain") },
        { label: "Fix cell", onSelect: () => assistActive("fix") },
        { label: "Optimize cell", onSelect: () => assistActive("optimize") },
        { label: "Add comments to cell", onSelect: () => assistActive("comment") },
        { label: "Diagnose error", onSelect: () => assistActive("diagnose") },
      ] },
      { label: "Add parameter…", onSelect: () => setDialog({ widget: null }) },
      { label: "Find…", shortcut: `${MOD}+F`, onSelect: () => setFind({ replace: false }) },
      { label: "Replace…", shortcut: `Ctrl+${ALT}+F`, onSelect: () => setFind({ replace: true }) },
    ],
    View: [
      { label: lineNumbers ? "Hide line numbers" : "Show line numbers", onSelect: () => setLineNumbers(!lineNumbers) },
      { label: wordWrap ? "Turn word wrap off" : "Turn word wrap on", onSelect: () => setWordWrap(!wordWrap) },
      { label: fullWidth ? "Centered layout" : "Full width layout", onSelect: () => setFullWidth(!fullWidth) },
      { type: "separator" },
      { label: "Collapse all cells", onSelect: () => setCollapsedAll(true) },
      { label: "Expand all cells", onSelect: () => setCollapsedAll(false) },
      { type: "separator" },
      { label: "Side panel", items: sidePanelItems },
    ],
    Run: [
      { label: "Run all", onSelect: () => nb.runSequence(allIds) },
      { label: "Run all above", onSelect: () => nb.runSequence(allIds.slice(0, Math.max(0, indexOf(activeId ?? "")))) },
      { label: "Run all below", onSelect: () => nb.runSequence(allIds.slice(Math.max(0, indexOf(activeId ?? "")))) },
      { label: "Clear", items: [{ label: "Clear all outputs", onSelect: () => clearOutputs() }, { label: "Clear selected cell output", onSelect: () => clearOutputs(nb.ids()) }] },
      { type: "separator" },
      { label: "Go to last run cell", disabled: !nb.lastRun, onSelect: () => nb.lastRun && focusWrapper(nb.lastRun) },
      { label: "Interrupt execution", shortcut: "I, I", disabled: !anyRunning, onSelect: nb.interrupt },
      { label: "New session in compute resource", onSelect: nb.restartKernel },
    ],
    Help: [
      { label: "Search actions", shortcut: `${MOD}+Shift+P`, onSelect: () => setDialog("palette") },
      { label: "Keyboard shortcuts", shortcut: "H", onSelect: () => setDialog("shortcuts") },
    ],
  };

  const paletteActions: PaletteAction[] = Object.entries(menus).flatMap(([group, entries]) =>
    entries.flatMap((e): PaletteAction[] => {
      if (!("label" in e) || typeof e.label !== "string" || e.type === "label") return [];
      const base = { shortcut: "shortcut" in e ? e.shortcut : undefined };
      if (e.items) return e.items.flatMap((s): PaletteAction[] => ("label" in s && typeof s.label === "string" && "onSelect" in s && s.onSelect ? [{ id: `${group}/${e.label}/${s.label}`, label: `${e.label}: ${s.label}`, run: s.onSelect, disabled: s.disabled }] : []));
      return e.onSelect ? [{ id: `${group}/${e.label}`, label: e.label, run: e.onSelect, disabled: e.disabled, ...base }] : [];
    }));

  const commandKey = (e: KeyboardEvent<HTMLDivElement>, cellId: string) => {
    if (e.target !== e.currentTarget) return;
    const k = e.key.toLowerCase();
    const mod = e.metaKey || e.ctrlKey;
    const i = indexOf(cellId);
    const go = (target: number) => { if (target >= 0 && target < allIds.length) focusWrapper(allIds[target]); };
    const stop = () => { e.preventDefault(); e.stopPropagation(); };
    if (mod && e.ctrlKey && e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) { stop(); nb.moveCells(nb.ids(), e.key === "ArrowUp" ? -1 : 1); return; }
    if (mod) {
      if (k === "x") { stop(); nb.copyCells(nb.ids()); nb.removeCells(nb.ids()); }
      else if (k === "c") { stop(); nb.copyCells(nb.ids()); }
      else if (k === "v") { stop(); nb.pasteCells(); }
      else if (k === "z") { stop(); if (e.shiftKey) nb.redo(); else nb.undo(); }
      else if (k === "a") { stop(); nb.setSelected(new Set(allIds)); }
      else if (k === "/") { stop(); skipSelected(); }
      else if (k === "f" && e.shiftKey) { stop(); formatSelected(); }
      else if (k === "enter") { stop(); nb.runSequence(nb.ids()); }
      else if (k === "i") { stop(); assistActive(); }
      return;
    }
    if (e.altKey && k === "enter") { stop(); nb.runSequence([cellId]).then(() => insertAt(i + 1)); return; }
    if (e.shiftKey && k === "enter") { stop(); runAndNext(cellId); return; }
    if (e.altKey && e.shiftKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) { stop(); nb.runSequence(e.key === "ArrowUp" ? allIds.slice(0, i) : allIds.slice(i)); return; }
    if (e.shiftKey && !e.altKey && (k === "arrowup" || k === "arrowdown")) {
      stop();
      const target = i + (k === "arrowup" ? -1 : 1);
      if (target < 0 || target >= allIds.length) return;
      const next = new Set(selected.size > 0 ? selected : [cellId]);
      if (next.has(allIds[target])) next.delete(cellId); else next.add(allIds[target]);
      nb.setSelected(next);
      nb.setActiveId(allIds[target]);
      requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-cell="${allIds[target]}"]`)?.focus());
      return;
    }
    if (e.shiftKey || e.altKey) return;
    if (k === "enter") { stop(); nb.focusCell(cellId); return; }
    if (k === "arrowup" || k === "k") { stop(); go(i - 1); return; }
    if (k === "arrowdown" || k === "j") { stop(); go(i + 1); return; }
    if (k === "a") { stop(); insertAt(i); return; }
    if (k === "b") { stop(); insertAt(i + 1); return; }
    if (k === "h") { stop(); setDialog("shortcuts"); return; }
    if (k === "t") { stop(); document.querySelector<HTMLInputElement>(`[data-cell="${cellId}"] input[data-title]`)?.focus(); return; }
    if (k === "d" || k === "i") {
      stop();
      // two-key chord: the first press is remembered on the cell element
      const data = e.currentTarget.dataset;
      if (data.chord === k && e.timeStamp - Number(data.chordAt) < 700) {
        delete data.chord;
        if (k === "d") nb.removeCells(nb.ids()); else nb.interrupt();
      } else { data.chord = k; data.chordAt = String(e.timeStamp); }
    }
  };

  // Global shortcuts: palette, save, find.
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      if (mod && e.shiftKey && e.key.toLowerCase() === "p") { e.preventDefault(); setDialog("palette"); }
      else if (mod && e.key.toLowerCase() === "s") { e.preventDefault(); save(); }
      else if (mod && e.key.toLowerCase() === "f" && !e.shiftKey && !(e.target as HTMLElement)?.closest?.(".monaco-editor")) { e.preventDefault(); setFind({ replace: false }); }
      else if (e.ctrlKey && e.altKey && e.key.toLowerCase() === "f") { e.preventDefault(); setFind({ replace: true }); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const actionsFor = (cellId: string, i: number): CellActions => ({
    select: (additive) => {
      nb.setActiveId(cellId);
      nb.setSelected(additive ? new Set([...selected, cellId]) : new Set());
    },
    change: (source) => nb.patchCell(cellId, { source }),
    setLanguage: (language) => nb.structural((c) => ({ ...c, cells: c.cells.map((x) => (x.id === cellId ? { ...x, language, source: resolveCell(x).magic ? resolveCell(x).code : x.source } : x)) })),
    setTitle: (title) => nb.patchCell(cellId, { title: title || undefined }),
    run: () => { nb.runSequence([cellId]); },
    interrupt: () => { nb.interrupt(); },
    runAndNext: () => { runAndNext(cellId); },
    runAndInsert: () => { nb.runSequence([cellId]).then(() => insertAt(i + 1)); },
    runAbove: () => { nb.runSequence(allIds.slice(0, i)); },
    runBelow: () => { nb.runSequence(allIds.slice(i)); },
    insertAbove: () => insertAt(i),
    insertBelow: () => insertAt(i + 1),
    remove: () => nb.removeCells([cellId]),
    cut: () => { nb.copyCells([cellId]); nb.removeCells([cellId]); },
    copy: () => nb.copyCells([cellId]),
    moveUp: () => nb.moveCells([cellId], -1),
    moveDown: () => nb.moveCells([cellId], 1),
    toggleSkip: () => nb.structural((c) => ({ ...c, cells: c.cells.map((x) => (x.id === cellId ? { ...x, skip: !x.skip } : x)) })),
    toggleCollapse: () => nb.patchCell(cellId, { collapsed: !cells[i].collapsed }),
    clearOutput: () => clearOutputs([cellId]),
    setViews: (views) => nb.setViews(cellId, views),
    addComment: () => { nb.setActiveId(cellId); setRight("comments"); },
    format: () => formatCell(cellId),
    copyLink: () => { copyText(`${window.location.origin}/workspace/notebook/${id}#cell-${cellId}`, "Link"); },
    commandMode: () => { (document.activeElement as HTMLElement | null)?.blur(); focusWrapper(cellId); },
    save,
    onEditor: (ed) => { if (ed) nb.editors.current.set(cellId, ed); },
    onKeyDown: (e) => commandKey(e, cellId),
    dragStart: (e: DragEvent) => { e.dataTransfer.setData("text/x-notebook-cell", cellId); e.dataTransfer.effectAllowed = "move"; },
    dragOver: (e: DragEvent) => { if (e.dataTransfer.types.includes("text/x-notebook-cell")) { e.preventDefault(); setDragOver(cellId); } },
    context: () => contextCells(nb.contentRef.current?.cells ?? [], i),
    drop: (e: DragEvent) => {
      const from = e.dataTransfer.getData("text/x-notebook-cell");
      setDragOver(null);
      if (from) { e.preventDefault(); nb.reorder(from, cellId); }
    },
  });

  useEffect(() => {
    // Scroll to #cell-<id> after the notebook loads.
    if (!content || !window.location.hash.startsWith("#cell-")) return;
    const target = window.location.hash.slice(6);
    requestAnimationFrame(() => { document.querySelector(`[data-cell="${target}"]`)?.scrollIntoView({ block: "center" }); nb.setActiveId(target); });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [content === null]);

  if (nb.loadError) {
    return (
      <div role="alert" className="flex h-full items-center justify-center bg-[var(--bg)] p-6">
        <ItemUnavailable status={nb.loadStatus} what="notebook" message={nb.loadError} />
      </div>
    );
  }
  if (!node || !content) return <NotebookSkeleton />;

  const kernelBusy = anyRunning || nb.kernel?.busy;
  const saveFailed = nb.autosave.status === "error";
  const saving = nb.autosave.status === "saving";
  const lastEditText = saveFailed ? "Save failed, retrying on next change" : saving ? "Saving..." : nb.lastEdit ? `Last edit was ${relativeTime(nb.lastEdit, now).toLowerCase()}` : "";
  const open = (cellId: string) => nb.comments.filter((m) => m.cell_id === cellId && !m.resolved).length;
  const openCommentCount = nb.comments.filter((m) => !m.resolved && content.cells.some((c) => c.id === m.cell_id)).length;
  const folders = node.breadcrumb.slice(0, -1);

  const railButton = (key: string, label: string, Glyph: typeof ListTree, hue: Hue, active: boolean, onClick: () => void, badge = 0) => (
    <Tooltip key={key} label={label} side="right">
      <button type="button" aria-label={label} aria-pressed={active} onClick={onClick}
        style={active ? { color: hueColor(hue), background: hueBg(hue), boxShadow: `inset 0 0 0 1px ${hueLine(hue)}` } : undefined}
        className={cx("relative grid size-8 cursor-pointer place-items-center rounded-lg", active ? "" : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>
        <Glyph size={16} />
        {badge > 0 && <span className="tnum absolute -right-1 -top-1 grid h-4 min-w-4 place-items-center rounded-full bg-[var(--accent-6)] px-1 text-[10px] font-semibold leading-none text-[var(--accent-fg)]">{badge}</span>}
      </button>
    </Tooltip>
  );
  const rail = "flex w-[46px] shrink-0 flex-col items-center gap-1.5 bg-[var(--surface-1)] pt-3";
  const menuTrigger = "h-7 cursor-pointer rounded-md px-2.5 text-[13px] font-medium text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]";
  const gapPill = "flex h-6 cursor-pointer items-center gap-1 rounded-full border border-[var(--line)] bg-[var(--surface-2)] px-2.5 text-[12px] text-[var(--muted)] hover:border-[var(--accent-line)] hover:bg-[var(--accent-bg)] hover:text-[var(--accent-text)]";
  const gapLine = "h-px flex-1 bg-[linear-gradient(90deg,transparent,var(--line-strong))] last:rotate-180";

  return (
    <div className="flex h-full min-h-0 bg-[var(--bg)]">
      <div className={cx(rail, "border-r border-[var(--divider)]")}>
        {LEFT_ICONS.map((l) => railButton(l.key, l.label, l.icon, l.hue, left === l.key, () => openLeft(l.key)))}
      </div>
      {left && (
        <aside className="flex w-[300px] shrink-0 flex-col border-r border-[var(--divider)]" aria-label={`${left} panel`}>
          {left === "toc" && <TocPanel nb={nb} onClose={() => setLeft(null)} />}
          {left === "files" && <FilesPanel node={node} onClose={() => setLeft(null)} />}
          {left === "catalog" && <CatalogPanel catalog={catalog} onInsert={insertIntoActive} onClose={() => setLeft(null)} />}
        </aside>
      )}

      <NotebookPaletteContext.Provider value={paletteContext}>
      <NotebookEditableContext.Provider value={nb.canEdit}>
      <main className="flex min-w-0 flex-1 flex-col">
        <div className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-[var(--divider)] px-4 py-1.5">
          <IconTile icon={<NotebookText />} hue="violet" size="md" glow />
          <div className="min-w-0 flex-1">
            <div className="flex min-w-0 items-center gap-1">
              <Tooltip label="Rename notebook">
                <button type="button" aria-label={`Rename notebook ${node.name}`} onClick={() => setDialog("rename")}
                  className="-mx-1 min-w-0 cursor-pointer truncate rounded px-1 text-[15px] font-semibold leading-5 hover:bg-[var(--hover)]">{node.name}</button>
              </Tooltip>
              <IconButton size="sm" label={node.starred ? "Remove from favorites" : "Add to favorites"} icon={<Star fill={node.starred ? "currentColor" : "none"} />}
                className={node.starred ? "text-[var(--warn)]!" : undefined} onClick={toggleStar} />
            </div>
            <div className="flex min-w-0 items-center gap-1 text-[12px] leading-4 text-[var(--muted)]" title={node.path}>
              {folders.map((c, i) => (
                <span key={c.id} className="flex min-w-0 items-center gap-1">
                  {i > 0 && <ChevronRight size={11} className="shrink-0 text-[var(--faint)]" />}
                  <Link href={`/workspace?f=${c.id}`} className="truncate hover:text-[var(--text)] hover:underline">{c.name}</Link>
                </span>
              ))}
            </div>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2 max-sm:w-full max-sm:justify-end">
            <NotebookGitControl nodeId={id} />
            <Button icon={<Clock />} onClick={() => setDialog("schedule")} aria-label="Schedule"><span className="max-xl:sr-only">Schedule</span></Button>
            {anyRunning
              ? <Button variant="danger" icon={<Square size={12} fill="currentColor" />} onClick={nb.interrupt}>Interrupt</Button>
              : <Button variant="primary" icon={<Play size={13} fill="currentColor" />} disabled={!nb.canRun} onClick={() => nb.runSequence(allIds)}>Run all</Button>}
            <Menu align="end" trigger={
              <button type="button" className="flex h-8 cursor-pointer items-center gap-2 rounded-full border border-[var(--control-border)] bg-[var(--surface-2)] px-3 text-[13px] hover:border-[var(--muted)]">
                {kernelBusy ? <Spinner size={12} /> : <StatusDot tone={nb.kernel?.running ? "ok" : "neutral"} />}<span className="max-sm:sr-only">Python kernel</span><ChevronDown size={14} className="text-[var(--muted)]" />
              </button>}
              items={[
                { type: "label", label: nb.kernel?.running ? (kernelBusy ? "Python kernel: busy" : `Python kernel: idle, ${nb.kernel.executions} run${nb.kernel.executions === 1 ? "" : "s"}`) : "Python kernel: starts on the first Python cell" },
                { label: "Restart kernel", disabled: anyRunning, onSelect: nb.restartKernel },
                { label: "Interrupt", disabled: !anyRunning, onSelect: nb.interrupt },
                { type: "separator" },
                { type: "label", label: `SQL cells run on the ${sqlEngine} warehouse` },
                { label: "Go to last run cell", disabled: !nb.lastRun, onSelect: () => nb.lastRun && focusWrapper(nb.lastRun) },
              ]} />
            <Button variant="primary" icon={<Share2 />} aria-label="Share" onClick={() => setDialog("share")}><span className="max-sm:sr-only">Share</span></Button>
            <Tooltip label="Close notebook"><Link href={`/workspace?f=${node.parent_id ?? "home"}`} aria-label="Close notebook" className="grid size-8 place-items-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"><X size={16} /></Link></Tooltip>
          </div>
        </div>

        <div className="flex h-9 shrink-0 items-center gap-0.5 overflow-x-auto border-b border-[var(--divider)] px-3 [&>*]:shrink-0">
          {Object.entries(menus).map(([name, items]) => (
            <Menu key={name} items={items} trigger={<button type="button" className={menuTrigger}>{name}</button>} />
          ))}
          <span aria-hidden className="mx-2 h-4 w-px bg-[var(--line-strong)]" />
          <Menu items={[{ type: "label", label: "Default language for new cells" }, ...(["python", "sql"] as const).map((l) => ({ label: l === "python" ? "Python" : "SQL", onSelect: () => nb.mutate((c) => ({ ...c, language: l })) }))]}
            trigger={<button type="button" className="cursor-pointer rounded-md" title="Default cell language" aria-label="Default cell language"><Badge tone={defaultLanguage === "sql" ? "cyan" : "info"} className="h-6">{defaultLanguage === "sql" ? "SQL" : "Python"}<ChevronDown className="opacity-70" /></Badge></button>} />
          <IconButton size="sm" label="Use the full width of the window" aria-label="Full width" icon={<MoveHorizontal />} active={fullWidth} onClick={() => setFullWidth(!fullWidth)} className="ml-1" />
          <button type="button" onClick={() => openRight("versions")} title={saveFailed && nb.autosave.error ? `${nb.autosave.error}. Open version history` : "Open version history"}
            className={cx("ml-auto flex h-7 cursor-pointer items-center gap-2 truncate rounded-md px-2 text-[12px] hover:bg-[var(--hover)]", saveFailed ? "text-[var(--err)]" : "text-[var(--muted)] hover:text-[var(--text)]")}>
            {saving ? <Spinner size={12} /> : <StatusDot tone={saveFailed ? "err" : nb.autosave.status === "dirty" ? "warn" : "ok"} />}{lastEditText}
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-auto" onMouseDown={(e) => { if (e.target === e.currentTarget && activeId) nb.setSelected(new Set()); }}>
          <div className={cx("mx-auto pb-40 pt-4", fullWidth ? "w-[calc(100%-96px)]" : "w-[min(1099px,calc(100%-96px))]")}>
            {nb.conflict && (
              <div role="alert" className="mb-3 flex flex-wrap items-center gap-3 rounded-lg border border-[var(--err)] bg-[var(--surface-2)] px-4 py-3 text-[13px]">
                <span className="min-w-0 flex-1">{nb.conflict}</span>
                <Button onClick={() => nb.resolveConflict("theirs")}>Load their version</Button>
                <Button variant="primary" onClick={() => nb.resolveConflict("mine")}>Keep mine</Button>
              </div>
            )}
            {nb.kernel?.running && nb.kernel.sandboxed === false && <UnsandboxedNote />}
            {!nb.canEdit && (
              <div role="status" className="mb-3 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-4 py-2.5 text-[13px] text-[var(--muted)]">
                {nb.canRun ? "You can run this notebook but not change it. Run output stays on your screen and is not saved." : "You can read this notebook but not change or run it."}
              </div>
            )}
            {find && content && <FindBar content={content} replaceMode={find.replace} onClose={() => setFind(null)} onGo={goToMatch} onReplaceAll={replaceAll} />}
            <WidgetBar widgets={content.widgets ?? []} onChange={(name, value) => nb.mutate((c) => ({ ...c, widgets: (c.widgets ?? []).map((w) => (w.name === name ? { ...w, value } : w)) }))} />
            {cells.map((cell, i) => (
              <div key={cell.id}>
                <div className={cx("group/gap relative h-7", dragOver === cell.id && "before:absolute before:inset-x-0 before:top-3 before:h-0.5 before:rounded-full before:bg-[var(--accent)] before:shadow-[0_0_10px_var(--accent)]")}>
                  <div className="absolute inset-x-0 top-1/2 flex -translate-y-1/2 items-center justify-center gap-2 opacity-0 transition-opacity group-hover/gap:opacity-100 focus-within:opacity-100">
                    <span className={gapLine} />
                    <button type="button" onClick={() => nb.insertCell(i, defaultLanguage === "sql" ? "sql" : "python")} className={gapPill}><Plus size={13} />Code</button>
                    <button type="button" onClick={() => nb.insertCell(i, "markdown")} className={gapPill}><Plus size={13} />Text</button>
                    <span className={gapLine} />
                  </div>
                </div>
                <CellView notebookId={id} cell={cell} index={i} total={cells.length} defaultLanguage={defaultLanguage} engine={sqlEngine} active={activeId === cell.id}
                  selected={selected.has(cell.id)} status={runs[cell.id]?.status ?? "idle"} startedAt={runs[cell.id]?.startedAt ?? null} live={nb.live[cell.id] ?? null}
                  lineNumbers={lineNumbers} tabSize={tabSize} wordWrap={wordWrap} openComments={open(cell.id)} autoFocus={false} actions={actionsFor(cell.id, i)} />
              </div>
            ))}
            <div className="mt-4 flex items-center justify-center gap-2" onDragOver={(e) => { if (e.dataTransfer.types.includes("text/x-notebook-cell")) e.preventDefault(); }}
              onDrop={(e) => { const from = e.dataTransfer.getData("text/x-notebook-cell"); if (from) { e.preventDefault(); nb.reorder(from, null); } }}>
              <span className={gapLine} />
              <button type="button" onClick={() => nb.insertCell(cells.length, defaultLanguage === "sql" ? "sql" : "python")} className={gapPill}><Plus size={13} />Code</button>
              <button type="button" onClick={() => nb.insertCell(cells.length, "markdown")} className={gapPill}><Plus size={13} />Text</button>
              <span className={gapLine} />
            </div>
          </div>
        </div>
      </main>
      </NotebookEditableContext.Provider>
      </NotebookPaletteContext.Provider>

      {right && (
        <aside className="flex w-[320px] shrink-0 flex-col border-l border-[var(--divider)]" aria-label={`${right} panel`}>
          {right === "versions" && <VersionsPanel nb={nb} id={id} onClose={() => setRight(null)} />}
          {right === "variables" && <VariablesPanel notebookId={id} onClose={() => setRight(null)} refreshKey={`${nb.kernel?.executions ?? 0}:${nb.restarts}`} onNames={setVarNames} />}
          {right === "params" && <ParametersPanel nb={nb} onClose={() => setRight(null)} onAdd={() => setDialog({ widget: null })} onEdit={(w) => setDialog({ widget: w })} />}
          {right === "info" && <InfoPanel node={node} content={content} onClose={() => setRight(null)} onStar={toggleStar} onShare={() => setDialog("share")} />}
          {right === "comments" && <CommentsPanel nb={nb} onClose={() => setRight(null)} />}
        </aside>
      )}
      <div className={cx(rail, "border-l border-[var(--divider)]")}>
        {RIGHT_ICONS.map((r) => railButton(r.key, r.label, r.icon, r.hue, right === r.key, () => openRight(r.key)))}
        {railButton("comments", "Comments", MessageSquare, "rose", right === "comments", () => openRight("comments"), openCommentCount)}
        <div className="mt-auto flex flex-col gap-1 pb-3">
          {railButton("palette", `Search actions (${MOD}+Shift+P)`, CommandIcon, "blue", false, () => setDialog("palette"))}
        </div>
      </div>

      {dialog === "share" && <ObjectAccessDialog open kind="notebook" objectId={node.id} title={node.name} link={`${window.location.origin}/workspace/notebook/${node.id}`} onClose={() => setDialog(null)} />}
      {dialog === "schedule" && <ScheduleDialog node={node} widgets={content.widgets ?? []} onClose={() => setDialog(null)} />}
      {dialog === "shortcuts" && <ShortcutsDialog onClose={() => setDialog(null)} />}
      {dialog === "palette" && <CommandPalette actions={paletteActions} onClose={() => setDialog(null)} />}
      {dialog === "move" && <MoveDialog node={node} onClose={() => setDialog(null)} onMoved={(n) => nb.setNode(n)} />}
      {dialog === "rename" && <RenameDialog name={node.name} onClose={() => setDialog(null)} onSubmit={(name) => patchNode({ name }, true)} />}
      {dialog === "import" && <ImportDialog parentId={node.parent_id ?? "home"} onClose={() => setDialog(null)} onImported={(r) => { setDialog(null); router.push(`/workspace/notebook/${r.node.id}`); }} />}
      {typeof dialog === "object" && dialog !== null && (
        <WidgetDialog initial={dialog.widget} existing={(content.widgets ?? []).map((w) => w.name)} onClose={() => setDialog(null)}
          onSave={(w) => { nb.mutate((c) => ({ ...c, widgets: dialog.widget ? (c.widgets ?? []).map((x) => (x.name === w.name ? w : x)) : [...(c.widgets ?? []), w] })); setDialog(null); }} />
      )}
    </div>
  );
}

