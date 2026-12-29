// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef } from "react";
import Editor, { loader } from "@monaco-editor/react";
import * as monaco from "monaco-editor/esm/vs/editor/editor.api";
import "monaco-editor/esm/vs/editor/editor.all";
import "monaco-editor/esm/vs/editor/standalone/browser/quickAccess/standaloneCommandsQuickAccess";
import "monaco-editor/esm/vs/editor/standalone/browser/quickAccess/standaloneGotoLineQuickAccess";
import "monaco-editor/esm/vs/basic-languages/sql/sql.contribution";
import { useLakehouseTheme } from "@/components/editor/monacoTheme";
import { useRevealKey } from "@/components/editor/useRevealKey";
import { EDITOR_DEFAULTS, monacoOptions, useEditorPrefs } from "@/components/admin/prefs";
import { ErrorBoundary } from "@/components/shell/ErrorBoundary";
import { AI_NAME } from "@/lib/brand";
import { registerSqlCompletion, type CatalogContext } from "./completion";
import { statementAt } from "./splitSql";

self.MonacoEnvironment = { getWorker: () => new Worker(new URL("monaco-editor/esm/vs/editor/editor.worker.js", import.meta.url)) };
loader.config({ monaco });

export type CodeEditor = monaco.editor.IStandaloneCodeEditor;

type AssistKind = "explain" | "optimize" | "comment" | "fix";

type Props = {
  path: string;
  value: string;
  onChange: (value: string) => void;
  onRun: () => void;
  onSave: () => void;
  onGenerate: () => void;
  onFormat: () => void;
  onSelectionChange: (hasSelection: boolean) => void;
  /** Right-click quick actions. Optional: editors that are not query tabs (dashboard datasets) have none. */
  onAssist?: (kind: AssistKind) => void;
  onMount: (editor: CodeEditor) => void;
  catalog: CatalogContext;
};

/** The editor's font: Menlo first, so it looks like the reference editor on macOS. */
export const EDITOR_FONT = 'Menlo, Monaco, Consolas, "Ubuntu Mono", "Source Code Pro", monospace';
/** Space above the first line; the empty-editor hint is placed at the same offset. */
export const EDITOR_PADDING_TOP = 10;

/** Theme name for the active page theme (oled, dark or light), defined from the design tokens. Shared by every Monaco view of the SQL editor. */
export function useEditorTheme(): string {
  return useLakehouseTheme(monaco);
}

const ACTIVE_CLASS = "ls-active-statement";
export const WRITTEN_CLASS = "ls-vyx-written";
let styled = false;
function injectActiveStatementStyle() {
  if (styled) return;
  styled = true;
  const el = document.createElement("style");
  el.textContent = `.${ACTIVE_CLASS}{border-left:2px solid color-mix(in srgb,var(--accent) 85%,transparent);margin-left:-2px}.${WRITTEN_CLASS}{background:color-mix(in srgb,var(--accent) 18%,transparent);border-left:2px solid var(--accent)}`;
  document.head.appendChild(el);
}

type LiveEditor = { editor: CodeEditor | null; catalog: () => CatalogContext };

/** Every mounted SQL editor (one per editor group). Monaco registers completion providers per language, not per editor, so one provider serves them all. */
const live = new Set<LiveEditor>();
let provider: monaco.IDisposable | null = null;

/** The catalog of the editor being typed in (the first one when none has focus). */
const owner = (): CatalogContext => ([...live].find((l) => l.editor?.hasTextFocus()) ?? [...live][0]).catalog();
const sharedContext: CatalogContext = {
  defaultSchema: () => owner().defaultSchema(),
  schemas: () => owner().schemas(),
  tables: (s) => owner().tables(s),
  columns: (s, t) => owner().columns(s, t),
};

export default function MonacoEditor(props: Props) {
  return <ErrorBoundary name="sql-editor" className="h-full"><MonacoEditorView key={useRevealKey()} {...props} /></ErrorBoundary>;
}

function MonacoEditorView({ path, value, onChange, onRun, onSave, onGenerate, onFormat, onSelectionChange, onAssist, onMount, catalog }: Props) {
  // Keybindings and the completion provider are registered once, so they read the latest props through refs.
  const [prefs] = useEditorPrefs();
  const theme = useEditorTheme();
  // The reference editor uses 13px text; a user who never changed the size keeps that look.
  const fontSize = prefs.fontSize === EDITOR_DEFAULTS.fontSize ? 13 : prefs.fontSize;
  const tabSize = prefs.tabSize === EDITOR_DEFAULTS.tabSize ? 2 : prefs.tabSize;
  const handlers = useRef({ onRun, onSave, onGenerate, onFormat, onSelectionChange, onAssist, catalog });
  useEffect(() => { handlers.current = { onRun, onSave, onGenerate, onFormat, onSelectionChange, onAssist, catalog }; });
  const entry = useRef<LiveEditor>({ editor: null, catalog: () => handlers.current.catalog });

  useEffect(() => {
    const mine = entry.current;
    live.add(mine);
    provider ??= registerSqlCompletion(monaco, sharedContext);
    return () => {
      live.delete(mine);
      if (live.size === 0) { provider?.dispose(); provider = null; }
    };
  }, []);

  return (
    <Editor
      height="100%"
      language="sql"
      path={path}
      value={value}
      theme={theme}
      onChange={(v) => onChange(v ?? "")}
      onMount={(editor, m) => {
        injectActiveStatementStyle();
        entry.current.editor = editor;
        // addAction is scoped to this editor; addCommand would be global and fire in every mounted editor group.
        const bind = (id: string, label: string, keybindings: number[], run: () => void) => editor.addAction({ id, label, keybindings, run });
        bind("ls.run", "Run query", [m.KeyMod.CtrlCmd | m.KeyCode.Enter], () => handlers.current.onRun());
        bind("ls.actions", "Search actions", [m.KeyMod.CtrlCmd | m.KeyMod.Shift | m.KeyCode.KeyP], () => editor.trigger("keyboard", "editor.action.quickCommand", null));
        bind("ls.save", "Save query", [m.KeyMod.CtrlCmd | m.KeyCode.KeyS], () => handlers.current.onSave());
        bind("ls.generate", "Generate with AI", [m.KeyMod.CtrlCmd | m.KeyCode.KeyI], () => handlers.current.onGenerate());
        // Right-click quick actions on the selection or the whole query. Without an onAssist handler (dashboard datasets) none are added.
        if (handlers.current.onAssist) {
          const quick = (kind: AssistKind, label: string, order: number) => editor.addAction({
            id: `ls.vyx.${kind}`, label: `${AI_NAME}: ${label}`, contextMenuGroupId: "9_vyx", contextMenuOrder: order, run: () => handlers.current.onAssist?.(kind),
          });
          quick("explain", "Explain", 1);
          quick("optimize", "Optimize", 2);
          quick("comment", "Add comments", 3);
          quick("fix", "Fix", 4);
        }
        bind("ls.format", "Format query", [m.KeyMod.CtrlCmd | m.KeyMod.Shift | m.KeyCode.KeyF], () => handlers.current.onFormat());
        editor.onDidChangeCursorSelection((e) => handlers.current.onSelectionChange(!e.selection.isEmpty()));
        const decorations = editor.createDecorationsCollection();
        const refresh = () => {
          const model = editor.getModel();
          const pos = editor.getPosition();
          if (!model || !pos) return;
          const stmt = statementAt(model.getValue(), model.getOffsetAt(pos));
          decorations.set(stmt
            ? [{ range: new m.Range(model.getPositionAt(stmt.start).lineNumber, 1, model.getPositionAt(stmt.end).lineNumber, 1), options: { isWholeLine: true, className: ACTIVE_CLASS } }]
            : []);
        };
        editor.onDidChangeCursorPosition(refresh);
        editor.onDidChangeModelContent(refresh);
        refresh();
        onMount(editor);
        editor.focus();
      }}
      options={{
        ...monacoOptions(prefs),
        fontSize,
        lineHeight: Math.round(fontSize * 1.54),
        tabSize,
        fontFamily: EDITOR_FONT,
        scrollBeyondLastLine: false,
        automaticLayout: true,
        padding: { top: EDITOR_PADDING_TOP, bottom: 8 },
        cursorBlinking: "smooth",
        cursorSmoothCaretAnimation: "on",
        smoothScrolling: true,
        roundedSelection: true,
        lineDecorationsWidth: 12,
        renderLineHighlight: "none",
        lineNumbersMinChars: 3,
        glyphMargin: false,
        folding: false,
        overviewRulerBorder: false,
        quickSuggestions: { other: true, comments: false, strings: false },
        suggestOnTriggerCharacters: true,
        dropIntoEditor: { enabled: true },
      }}
    />
  );
}
