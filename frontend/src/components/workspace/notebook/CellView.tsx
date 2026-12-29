// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { AlertCircle, Check, ChevronDown, ChevronRight, Eye, GripVertical, Maximize2, MessageSquare, Minimize2, MoreVertical, Pencil, Play, Sparkles, Square, Trash2 } from "lucide-react";
import { Badge, IconButton, Menu, Spinner, cx, type BadgeTone, type MenuEntry } from "@/components/shell";
import { SAFE_MARKDOWN } from "@/components/ai/Markdown";
import { useHeldPermission } from "@/components/auth/session";
import { AssistantBar, AssistantCard } from "@/components/ai/vyx/notebook/CellAssistant";
import type { ContextCell } from "@/components/ai/vyx/notebook/api";
import { useCellAssistant } from "@/components/ai/vyx/notebook/useCellAssistant";
import type { CellLanguage, NotebookCell, Viz } from "../types";
import CellEditor, { type CellEditorHandle } from "./CellEditor";
import CellOutputView, { type LiveOutput } from "./CellOutput";
import { ALT, LANGUAGE_LABEL, MOD, SHELL_REASON, isShellCell, relativeTime, resolveCell, shortDuration } from "./lang";
import { CellFullscreenContext } from "./fullscreen";
import "./notebook.css";

export type RunStatus = "idle" | "queued" | "running";

export type CellActions = {
  select: (additive: boolean) => void;
  change: (source: string) => void;
  setLanguage: (language: CellLanguage) => void;
  setTitle: (title: string) => void;
  run: () => void;
  runAndNext: () => void;
  runAndInsert: () => void;
  interrupt: () => void;
  runAbove: () => void;
  runBelow: () => void;
  insertAbove: () => void;
  insertBelow: () => void;
  remove: () => void;
  cut: () => void;
  copy: () => void;
  moveUp: () => void;
  moveDown: () => void;
  toggleSkip: () => void;
  toggleCollapse: () => void;
  clearOutput: () => void;
  setViews: (views: Viz[]) => void;
  addComment: () => void;
  format: () => void;
  copyLink: () => void;
  commandMode: () => void;
  save: () => void;
  onEditor: (editor: CellEditorHandle | null) => void;
  onKeyDown: (e: KeyboardEvent<HTMLDivElement>) => void;
  dragStart: (e: DragEvent) => void;
  dragOver: (e: DragEvent) => void;
  drop: (e: DragEvent) => void;
  /** The cells around this one, given to the Vyx assistant as context. */
  context: () => ContextCell[];
};

function RunStatusText({ cell, status, startedAt }: { cell: NotebookCell; status: RunStatus; startedAt: number | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (status !== "running" && !cell.output) return;
    const t = setInterval(() => setNow(Date.now()), status === "running" ? 500 : 30_000);
    return () => clearInterval(t);
  }, [status, cell.output]);
  if (status === "queued") return <span className="flex items-center gap-1.5 text-[12px] text-[var(--muted)]"><Spinner size={12} />Waiting</span>;
  if (status === "running") return <span className="flex items-center gap-1.5 text-[12px] text-[var(--accent-text)]"><Spinner size={12} />Running{startedAt ? ` (${shortDuration(now - startedAt)})` : ""}</span>;
  if (!cell.output) return null;
  if (cell.output.error) return <Badge tone="err" icon={<AlertCircle />}>Failed</Badge>;
  return (
    <span className="flex items-center gap-1.5 text-[12px] text-[var(--muted)]">
      <Check size={14} className="text-[var(--ok)]" />{relativeTime(cell.output.ran_at, now)} ({shortDuration(cell.output.duration_ms)})
    </span>
  );
}

const LANGUAGE_TONE: Record<CellLanguage, BadgeTone | "violet" | "cyan"> = { python: "info", sql: "cyan", markdown: "violet" };

export default function CellView({ notebookId, cell, index, total, defaultLanguage, engine, active, selected, status, startedAt, live, lineNumbers, tabSize, wordWrap, openComments, autoFocus, actions }: {
  notebookId: string; cell: NotebookCell; index: number; total: number; defaultLanguage: "python" | "sql"; engine: string; active: boolean; selected: boolean;
  status: RunStatus; startedAt: number | null; live: LiveOutput | null; lineNumbers: boolean; tabSize: number; wordWrap: boolean; openComments: number;
  autoFocus: boolean; actions: CellActions;
}) {
  const { language, code, magic } = resolveCell(cell);
  const shellBlocked = !useHeldPermission("shell.execute") && isShellCell(cell.source);
  const isMd = language === "markdown";
  const [editingMd, setEditingMd] = useState(cell.source === "");
  const [hover, setHover] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [holdHeight, setHoldHeight] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const rendering = isMd && !editingMd;
  const busy = status !== "idle";
  /** The thin bar on the cell's left edge shows its state: running, failed, or finished. */
  const stripe = busy ? "bg-[var(--accent)] shadow-[0_0_10px_var(--accent)] animate-[ls-pulse_1.1s_ease-in-out_infinite]"
    : cell.output?.error ? "bg-[var(--err)]" : cell.output ? "bg-[var(--ok)] opacity-60" : "bg-transparent";
  const showTools = active || hover || fullscreen;
  const mdSource = magic ? code : cell.source;
  const editorRef = useRef<CellEditorHandle | null>(null);
  const assist = useCellAssistant({ cell, index, engine, getEditor: () => editorRef.current, getContext: actions.context, change: actions.change, run: actions.run });

  // Full screen is a fixed-position mode of this same element, so the editor and cell state are never remounted. A spacer keeps the notebook scroll position meanwhile.
  const toggleFullscreen = () => {
    if (!fullscreen) setHoldHeight(root.current?.offsetHeight ?? 0);
    setFullscreen(!fullscreen);
  };
  useEffect(() => {
    if (!fullscreen) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    // Escape with focus outside the editor. Bubble phase so menus and widgets that handle it first win.
    const onEscape = (e: globalThis.KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (document.querySelector("[role=menu], [role=dialog]")) return;
      setFullscreen(false);
    };
    document.addEventListener("keydown", onEscape);
    return () => {
      document.body.style.overflow = previous;
      document.removeEventListener("keydown", onEscape);
    };
  }, [fullscreen]);
  // Capture phase: Monaco consumes the keys it sees first, so full screen shortcuts are taken before the event reaches the editor.
  const onShortcutCapture = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      // The editor's suggest, find and parameter hint widgets close first.
      if (!fullscreen || document.querySelector(".suggest-widget.visible, .find-widget.visible, .parameter-hints-widget.visible, [role=menu], [role=dialog]") || (e.target as HTMLElement).closest("[data-vyx-assist]")) return;
      e.preventDefault();
      e.stopPropagation();
      setFullscreen(false);
      return;
    }
    if (!(e.metaKey || e.ctrlKey) || !e.shiftKey || e.key.toLowerCase() !== "e") return;
    e.preventDefault();
    e.stopPropagation();
    toggleFullscreen();
  };

  const runKey = (andNext: boolean) => {
    if (isMd) { setEditingMd(false); if (andNext) actions.runAndNext(); return; }
    if (shellBlocked) return;
    if (andNext) actions.runAndNext(); else actions.run();
  };

  const menu: MenuEntry[] = [
    { label: "Cut cell", shortcut: `${MOD}+X`, onSelect: actions.cut },
    { label: "Copy cell", shortcut: `${MOD}+C`, onSelect: actions.copy },
    { label: "Delete cell", shortcut: "D, D", onSelect: actions.remove },
    { type: "separator" },
    { label: "Insert cell above", shortcut: "A", onSelect: actions.insertAbove },
    { label: "Insert cell below", shortcut: "B", onSelect: actions.insertBelow },
    { label: "Move up", shortcut: `Ctrl+${ALT}+Up`, disabled: index === 0, onSelect: actions.moveUp },
    { label: "Move down", shortcut: `Ctrl+${ALT}+Down`, disabled: index === total - 1, onSelect: actions.moveDown },
    { type: "separator" },
    { label: "Vyx assistant", disabled: isMd, items: [
      { label: "Generate code", shortcut: `${MOD}+I`, onSelect: () => assist.open() },
      { label: "Explain", onSelect: () => assist.open("explain") },
      { label: "Fix", onSelect: () => assist.open("fix") },
      { label: "Optimize", onSelect: () => assist.open("optimize") },
      { label: "Add comments", onSelect: () => assist.open("comment") },
      { label: "Diagnose error", disabled: !assist.hasError, onSelect: () => assist.open("diagnose") },
    ] },
    { label: "Add comment", onSelect: actions.addComment },
    { label: "Format SQL", shortcut: `${MOD}+Shift+F`, disabled: language !== "sql", onSelect: actions.format },
    { label: cell.title ? "Remove title" : "Add title", shortcut: "T", onSelect: () => (cell.title ? actions.setTitle("") : document.querySelector<HTMLInputElement>(`[data-cell="${cell.id}"] input[data-title]`)?.focus()) },
    { label: "Clear output", disabled: !cell.output, onSelect: actions.clearOutput },
    { label: cell.skip ? "Unskip cell" : "Skip cell", shortcut: `${MOD}+/`, onSelect: actions.toggleSkip },
    { type: "separator" },
    { label: fullscreen ? "Exit full screen" : "Full screen", shortcut: `${MOD}+Shift+E`, onSelect: toggleFullscreen },
    { label: "Copy link to cell", onSelect: actions.copyLink },
  ];
  const runMenu: MenuEntry[] = [
    { label: "Run cell", shortcut: `${MOD}+Enter`, disabled: shellBlocked, description: shellBlocked ? "Needs shell.execute" : undefined, onSelect: actions.run },
    { label: "Run all above", shortcut: `${ALT}+Shift+Up`, disabled: index === 0, onSelect: actions.runAbove },
    { label: "Run all below", shortcut: `${ALT}+Shift+Down`, disabled: index === total - 1, onSelect: actions.runBelow },
  ];
  const langMenu: MenuEntry[] = [
    { type: "label", label: "Change the language in this cell by selecting one below." },
    ...(["markdown", "python", "sql"] as CellLanguage[]).map((l) => ({
      label: l === defaultLanguage ? `${LANGUAGE_LABEL[l]} (Notebook default)` : LANGUAGE_LABEL[l], onSelect: () => actions.setLanguage(l),
    })),
  ];

  const header = (
    <div className="flex h-11 items-center gap-2 px-2.5">
      <div className="flex min-w-0 flex-1 items-center gap-2">
        {rendering ? (
          <IconButton size="sm" label="Edit markdown" icon={<Pencil />} onClick={() => setEditingMd(true)} />
        ) : (
          <div className={cx("flex h-7 shrink-0 items-center overflow-hidden rounded-md",
            busy ? "bg-[var(--err-bg)] text-[var(--err)] shadow-[inset_0_0_0_1px_var(--accent-6-line)]"
              : active ? "ls-primary" : "bg-[var(--surface-3)] text-[var(--muted)] shadow-[inset_0_0_0_1px_var(--line)] hover:text-[var(--text)]")}>
            <button type="button" aria-label={busy ? "Stop" : isMd ? "Render markdown" : shellBlocked ? SHELL_REASON : "Run cell"} title={shellBlocked && !busy ? SHELL_REASON : undefined}
              disabled={shellBlocked && !busy} onClick={() => (isMd ? runKey(false) : busy ? actions.interrupt() : actions.run())}
              className="grid h-7 w-7 cursor-pointer place-items-center disabled:cursor-not-allowed disabled:opacity-50">
              {busy ? <Square size={12} fill="currentColor" /> : <Play size={13} fill="currentColor" />}
            </button>
            {!isMd && (
              <Menu trigger={<button type="button" aria-label="Run options" className={cx("grid h-7 w-5 cursor-pointer place-items-center border-l", busy ? "border-[var(--accent-6-line)]" : active ? "border-[color-mix(in_srgb,var(--on-grad)_28%,transparent)]" : "border-[var(--line)]")}><ChevronDown size={14} /></button>} items={runMenu} />
            )}
          </div>
        )}
        <RunStatusText cell={cell} status={status} startedAt={startedAt} />
        {cell.skip && <Badge tone="warn">Skipped</Badge>}
        {openComments > 0 && <Badge icon={<MessageSquare />}>{openComments}</Badge>}
      </div>
      <input data-title aria-label="Cell title" value={cell.title ?? ""} placeholder={String(index + 1)} onChange={(e) => actions.setTitle(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" || e.key === "Escape") e.currentTarget.blur(); e.stopPropagation(); }}
        className="h-7 w-[min(200px,28%)] rounded-md border border-transparent bg-transparent px-2 text-center text-[13px] font-medium outline-none placeholder:text-[var(--faint)] hover:border-[var(--control-border)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]" />
      <div className={cx("flex min-w-0 flex-1 items-center justify-end gap-0.5", !showTools && "invisible")}>
        <Menu align="end" trigger={<button type="button" aria-label="Change cell language" className="mr-1 cursor-pointer rounded-md hover:brightness-125"><Badge tone={LANGUAGE_TONE[language]} className="h-6">{LANGUAGE_LABEL[language]}<ChevronDown className="opacity-70" /></Badge></button>} items={langMenu} />
        {isMd && !rendering && <IconButton size="sm" label="Preview" icon={<Eye />} onClick={() => setEditingMd(false)} aria-label="Preview markdown" />}
        {!isMd && (
          <IconButton size="sm" label={`Generate with Vyx (${MOD}+I)`} aria-label="Vyx assistant" icon={<Sparkles className="text-[var(--accent-2)]" />} active={assist.stage.kind !== "closed"}
            onClick={() => (assist.stage.kind === "closed" ? assist.open() : assist.close())}
            className={assist.stage.kind === "closed" ? undefined : "bg-[var(--accent-2-bg)]!"} />
        )}
        <IconButton size="sm" label={fullscreen ? `Exit full screen (Esc, ${MOD}+Shift+E)` : `Full screen (${MOD}+Shift+E)`} aria-label={fullscreen ? "Exit full screen" : "Full screen cell"}
          icon={fullscreen ? <Minimize2 /> : <Maximize2 />} onClick={toggleFullscreen} />
        <IconButton size="sm" label="Delete cell" icon={<Trash2 />} onClick={actions.remove} className="hover:text-[var(--err)]!" />
        <Menu align="end" trigger={<IconButton size="sm" label="Cell actions" icon={<MoreVertical />} tooltip={false} />} items={menu} />
      </div>
    </div>
  );

  return (
    <>
      {fullscreen && <div aria-hidden style={{ height: holdHeight }} />}
      <CellFullscreenContext.Provider value={fullscreen}>
    <div ref={root} data-cell={cell.id} tabIndex={-1} onKeyDownCapture={onShortcutCapture} onKeyDown={actions.onKeyDown} onMouseDown={(e) => actions.select(e.shiftKey || e.metaKey || e.ctrlKey)}
      onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)} onDragOver={actions.dragOver} onDrop={actions.drop}
      className={cx("group outline-none", fullscreen ? "fixed inset-0 z-[55] flex flex-col overflow-auto bg-[var(--bg)] px-4 pb-6 pt-2"
        : cx("relative rounded-lg border transition-[border-color,box-shadow,background-color]",
          active ? "border-[var(--accent-line)] shadow-[0_0_0_1px_var(--accent-line),0_0_32px_-14px_var(--accent)]"
            : selected ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]"
            : rendering ? "border-transparent hover:border-[var(--line)]" : "border-[var(--line)] hover:border-[var(--line-strong)]",
          rendering ? "bg-transparent hover:bg-[var(--surface-1)]" : "bg-[var(--surface-2)] shadow-[var(--shadow-card)]"), cell.skip && "opacity-60")}>
      {!fullscreen && !rendering && <span aria-hidden className={cx("pointer-events-none absolute -left-px bottom-3 top-3 w-[3px] rounded-full", stripe)} />}
      <div className={cx("absolute -left-9 top-2.5 flex flex-col items-center gap-0.5 text-[var(--muted)]", (!showTools || fullscreen) && "invisible")}>
        <span draggable onDragStart={actions.dragStart} className="cursor-grab rounded p-0.5 hover:bg-[var(--hover)] hover:text-[var(--text)] active:cursor-grabbing" title="Drag to move cell"><GripVertical size={16} /></span>
        <IconButton size="sm" label={cell.collapsed ? "Expand cell" : "Collapse cell"} icon={cell.collapsed ? <ChevronRight /> : <ChevronDown />} onClick={actions.toggleCollapse} className="size-5!" />
      </div>
      {(!rendering || showTools) && header}
      {(!cell.collapsed || fullscreen) && (
        <>
          {rendering ? (
            <div className="nb-md cursor-text px-4 py-2" onDoubleClick={() => setEditingMd(true)} title="Double-click to edit">
              {mdSource.trim() ? <ReactMarkdown remarkPlugins={[remarkGfm]} components={SAFE_MARKDOWN}>{mdSource}</ReactMarkdown> : <span className="text-[var(--muted)]">Empty markdown cell</span>}
            </div>
          ) : (
            <div className="pb-3 pl-1 pr-2 pt-0.5">
              <CellEditor path={`inmemory://notebook/${notebookId}/${cell.id}.${language === "python" ? "py" : language === "sql" ? "sql" : "md"}`} value={cell.source}
                language={language} lineNumbers={lineNumbers || active} tabSize={tabSize} wordWrap={wordWrap} autoFocus={autoFocus}
                placeholder={isMd ? "Write markdown, press Shift+Enter to render" : "Start typing, or press Shift+Enter to run"}
                onChange={actions.change} onFocus={() => actions.select(false)} onMount={(ed) => { editorRef.current = ed; actions.onEditor(ed); }}
                onKeys={{
                  run: () => runKey(false), runAndNext: () => runKey(true), runAndInsert: actions.runAndInsert, exit: actions.commandMode,
                  insertBelow: actions.insertBelow, insertAbove: actions.insertAbove, moveUp: actions.moveUp, moveDown: actions.moveDown,
                  save: actions.save, format: actions.format, assist: (mode) => assist.open(mode),
                }} />
            </div>
          )}
          {shellBlocked && <p role="note" className="mx-3 mb-2 text-[12px] leading-4 text-[var(--muted)]">{SHELL_REASON}</p>}
          {!rendering && <AssistantBar a={assist} running={busy} />}
          {!isMd && (cell.output || live) && (
            <CellOutputView output={status === "running" ? null : cell.output} live={status === "running" ? live : null} views={cell.views ?? []}
              sqlNote={language === "sql"} fileName={cell.title || `cell-${index + 1}`} onViews={actions.setViews}
              onDiagnose={() => assist.open("diagnose")} onFix={() => assist.open("fix")} />
          )}
          <AssistantCard a={assist} />
        </>
      )}
    </div>
      </CellFullscreenContext.Provider>
    </>
  );
}
