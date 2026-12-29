// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useContext, useEffect, useRef, useState } from "react";
import Editor, { loader } from "@monaco-editor/react";
import * as monaco from "monaco-editor/esm/vs/editor/editor.api";
import "monaco-editor/esm/vs/editor/editor.all";
import "monaco-editor/esm/vs/basic-languages/sql/sql.contribution";
import "monaco-editor/esm/vs/basic-languages/python/python.contribution";
import "monaco-editor/esm/vs/basic-languages/markdown/markdown.contribution";
import { registerSqlCompletion, type CatalogContext } from "@/components/sql/completion";
import type { AssistMode } from "@/components/ai/vyx/notebook/api";
import { useRevealKey } from "@/components/editor/useRevealKey";
import { NotebookEditableContext } from "./fullscreen";

if (typeof self !== "undefined") {
  self.MonacoEnvironment = { getWorker: () => new Worker(new URL("monaco-editor/esm/vs/editor/editor.worker.js", import.meta.url)) };
}
loader.config({ monaco });

export type CellEditorHandle = monaco.editor.IStandaloneCodeEditor;

const THEME = "lakehouse-notebook";

const PY_KEYWORDS = ["and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del", "elif", "else", "except", "False",
  "finally", "for", "from", "global", "if", "import", "in", "is", "lambda", "None", "nonlocal", "not", "or", "pass", "raise", "return",
  "True", "try", "while", "with", "yield"];
const PY_BUILTINS = ["abs", "all", "any", "bool", "dict", "enumerate", "filter", "float", "format", "int", "isinstance", "len", "list", "map",
  "max", "min", "open", "print", "range", "repr", "reversed", "round", "set", "sorted", "str", "sum", "tuple", "type", "zip"];
const PY_HELPERS: { label: string; insert: string; detail: string }[] = [
  { label: "display", insert: "display(${1:df})", detail: "Show a DataFrame as a table" },
  { label: "sql", insert: 'sql("${1:select 1}")', detail: "Run SQL and return a DataFrame" },
  { label: "dbutils.widgets.text", insert: 'dbutils.widgets.text("${1:name}", "${2:default}")', detail: "Create a text widget" },
  { label: "dbutils.widgets.dropdown", insert: 'dbutils.widgets.dropdown("${1:name}", "${2:a}", ["${2:a}", "${3:b}"])', detail: "Create a dropdown widget" },
  { label: "dbutils.widgets.combobox", insert: 'dbutils.widgets.combobox("${1:name}", "${2:a}", ["${2:a}", "${3:b}"])', detail: "Create a combobox widget" },
  { label: "dbutils.widgets.multiselect", insert: 'dbutils.widgets.multiselect("${1:name}", "${2:a}", ["${2:a}", "${3:b}"])', detail: "Create a multiselect widget" },
  { label: "dbutils.widgets.get", insert: 'dbutils.widgets.get("${1:name}")', detail: "Read a widget value" },
  { label: "dbutils.notebook.exit", insert: 'dbutils.notebook.exit("${1:value}")', detail: "Stop the notebook and return a value" },
  { label: "displayHTML", insert: 'displayHTML("${1:<b>html</b>}")', detail: "Show HTML below the cell" },
  { label: "pd", insert: "pd", detail: "pandas" },
  { label: "duckdb", insert: "duckdb", detail: "duckdb" },
];

/** What the shared completion providers read. Set by the notebook that is open. */
const shared: { catalog: CatalogContext | null; variables: () => string[]; editors: number; disposables: monaco.IDisposable[] } = {
  catalog: null, variables: () => [], editors: 0, disposables: [],
};

export function setCompletionSources(catalog: CatalogContext, variables: () => string[]) {
  shared.catalog = catalog;
  shared.variables = variables;
}

/** Re-applies the theme when the app switches between oled, dark and light while a notebook is open. */
let themeWatch: MutationObserver | null = null;

function acquireProviders() {
  if (shared.editors++ > 0) return;
  themeWatch = new MutationObserver(() => { defineTheme(monaco); monaco.editor.setTheme(THEME); });
  themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  const none: CatalogContext = { defaultSchema: () => "", schemas: () => [], tables: () => [], columns: async () => [] };
  const ctx = () => shared.catalog ?? none;
  shared.disposables.push(registerSqlCompletion(monaco, {
    defaultSchema: () => ctx().defaultSchema(), schemas: () => ctx().schemas(), tables: (s) => ctx().tables(s), columns: (s, t) => ctx().columns(s, t),
  }));
  const K = monaco.languages.CompletionItemKind;
  shared.disposables.push(monaco.languages.registerCompletionItemProvider("python", {
    triggerCharacters: ["."],
    provideCompletionItems(model, position) {
      const word = model.getWordUntilPosition(position);
      const range = { startLineNumber: position.lineNumber, endLineNumber: position.lineNumber, startColumn: word.startColumn, endColumn: word.endColumn };
      const snippet = monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet;
      return {
        suggestions: [
          ...shared.variables().map((v) => ({ label: v, kind: K.Variable, insertText: v, detail: "kernel variable", range, sortText: "0" + v })),
          ...PY_HELPERS.map((h) => ({ label: h.label, kind: K.Function, insertText: h.insert, insertTextRules: snippet, detail: h.detail, range, sortText: "1" + h.label })),
          ...PY_BUILTINS.map((b) => ({ label: b, kind: K.Function, insertText: b, range, sortText: "2" + b })),
          ...PY_KEYWORDS.map((k) => ({ label: k, kind: K.Keyword, insertText: k, range, sortText: "3" + k })),
        ],
      };
    },
  }));
}

function releaseProviders() {
  if (--shared.editors > 0) return;
  shared.disposables.splice(0).forEach((d) => d.dispose());
  themeWatch?.disconnect();
  themeWatch = null;
}

/** A theme token as the #rrggbb or #rrggbbaa string Monaco accepts (it rejects #fff and rgba()). Surfaces come from the app tokens so the editor sits flush on the cell. */
function tokenColor(name: string): string {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const ctx = document.createElement("canvas").getContext("2d");
  if (!ctx) return raw;
  ctx.fillStyle = raw; // the canvas resolves shorthand hex and color functions to #rrggbb or rgba(r, g, b, a)
  const css = ctx.fillStyle;
  const m = /^rgba\((\d+), (\d+), (\d+), ([\d.]+)\)$/.exec(css);
  if (!m) return css;
  const hex = (n: number) => Math.round(n).toString(16).padStart(2, "0");
  return `#${hex(+m[1])}${hex(+m[2])}${hex(+m[3])}${hex(+m[4] * 255)}`;
}

/** Syntax colors are literal on purpose (a code palette, not UI chrome), one set per background: oled and dark share the dark set. */
const SYNTAX = {
  dark: { keyword: "b99cff", string: "7ee0b0", number: "f5c26b", comment: "7d8aa0", operator: "9fb0c8", predefined: "6fd3ee", type: "ffa86b", tag: "f08aa8" },
  light: { keyword: "6d3fd9", string: "047857", number: "b45309", comment: "667085", operator: "475569", predefined: "0e7490", type: "c2410c", tag: "be185d" },
};

function defineTheme(m: typeof monaco) {
  const light = document.documentElement.dataset.theme === "light";
  const s = light ? SYNTAX.light : SYNTAX.dark;
  const bg = tokenColor("--surface-2");
  const clear = `${tokenColor("--bg")}00`;
  m.editor.defineTheme(THEME, {
    base: light ? "vs" : "vs-dark",
    inherit: true,
    rules: [
      { token: "keyword", foreground: s.keyword },
      { token: "string", foreground: s.string },
      { token: "number", foreground: s.number },
      { token: "comment", foreground: s.comment, fontStyle: "italic" },
      { token: "operator", foreground: s.operator },
      { token: "predefined", foreground: s.predefined },
      { token: "type", foreground: s.type },
      { token: "tag", foreground: s.tag },
    ],
    colors: {
      "editor.background": bg,
      "editor.foreground": tokenColor("--text"),
      "editor.lineHighlightBackground": bg,
      "editor.lineHighlightBorder": bg,
      "editorLineNumber.foreground": tokenColor("--faint"),
      "editorLineNumber.activeForeground": tokenColor("--text"),
      "editorGutter.background": bg,
      "editorCursor.foreground": tokenColor("--accent"),
      "editor.selectionBackground": tokenColor("--selected"),
      "editor.inactiveSelectionBackground": tokenColor("--hover"),
      "editorBracketMatch.background": tokenColor("--accent-bg"),
      "editorBracketMatch.border": tokenColor("--accent-line"),
      "scrollbar.shadow": clear,
      "scrollbarSlider.background": clear,
      "scrollbarSlider.hoverBackground": clear,
      "scrollbarSlider.activeBackground": clear,
      "editorOverviewRuler.border": clear,
      "editorOverviewRuler.background": clear,
      "editorWidget.background": tokenColor("--surface-3"),
      "editorWidget.border": tokenColor("--line-strong"),
      "editorSuggestWidget.background": tokenColor("--surface-3"),
      "editorSuggestWidget.border": tokenColor("--line-strong"),
      "editorSuggestWidget.selectedBackground": tokenColor("--selected"),
      "editorHoverWidget.background": tokenColor("--surface-3"),
      "editorHoverWidget.border": tokenColor("--line-strong"),
      "diffEditor.insertedTextBackground": tokenColor("--ok-bg"),
      "diffEditor.insertedLineBackground": tokenColor("--ok-bg"),
      "diffEditor.removedTextBackground": tokenColor("--err-bg"),
      "diffEditor.removedLineBackground": tokenColor("--err-bg"),
    },
  });
}

type Props = {
  path: string;
  value: string;
  language: "python" | "sql" | "markdown";
  /** Show line numbers (the focused cell does). */
  lineNumbers: boolean;
  tabSize: number;
  wordWrap: boolean;
  placeholder: string;
  autoFocus: boolean;
  onChange: (value: string) => void;
  onFocus: () => void;
  onMount: (editor: CellEditorHandle) => void;
  onKeys: {
    run: () => void;
    runAndNext: () => void;
    runAndInsert: () => void;
    exit: () => void;
    insertBelow: () => void;
    insertAbove: () => void;
    moveUp: () => void;
    moveDown: () => void;
    save: () => void;
    format: () => void;
    /** Opens the Vyx prompt for this cell. */
    assist: (mode?: AssistMode) => void;
  };
};

export default function CellEditor(props: Props) {
  return <CellEditorView key={useRevealKey()} {...props} />;
}

function CellEditorView({ path, value, language, lineNumbers, tabSize, wordWrap, placeholder, autoFocus, onChange, onFocus, onMount, onKeys }: Props) {
  const [height, setHeight] = useState(Math.max(20, value.split("\n").length * 20));
  const keys = useRef(onKeys);
  const focusRef = useRef(onFocus);
  const editorRef = useRef<CellEditorHandle | null>(null);
  const assistKey = useRef<monaco.editor.IContextKey<boolean> | null>(null);
  useEffect(() => { keys.current = onKeys; focusRef.current = onFocus; });
  useEffect(() => { acquireProviders(); return releaseProviders; }, []);
  const editable = useContext(NotebookEditableContext);
  useEffect(() => { editorRef.current?.updateOptions({ readOnly: !editable }); }, [editable]);
  useEffect(() => {
    editorRef.current?.updateOptions({ lineNumbers: lineNumbers ? "on" : "off", tabSize, wordWrap: wordWrap ? "on" : "off" });
  }, [lineNumbers, tabSize, wordWrap]);
  useEffect(() => { assistKey.current?.set(language !== "markdown"); }, [language]);

  return (
    <div className="relative" style={{ height }}>
      {value === "" && <div className="pointer-events-none absolute left-[36px] top-0 z-[1] text-[13px] leading-5 text-[var(--muted)] mono">{placeholder}</div>}
      <Editor
        height={height}
        language={language}
        path={path}
        value={value}
        theme={THEME}
        loading={null}
        onChange={(v) => onChange(v ?? "")}
        beforeMount={defineTheme}
        onMount={(editor, m) => {
          editorRef.current = editor;
          const K = m.KeyCode, M = m.KeyMod;
          // addCommand is global to every editor on the page (the last one mounted would win); addAction scopes the keybinding to this editor and removes it on dispose.
          const bind = (id: string, label: string, keybinding: number, run: () => void, precondition?: string) =>
            editor.addAction({ id: `notebook.${id}`, label, keybindings: [keybinding], precondition, run });
          bind("runAndNext", "Run cell and select next", M.Shift | K.Enter, () => keys.current.runAndNext());
          bind("run", "Run cell", M.CtrlCmd | K.Enter, () => keys.current.run());
          bind("runAndInsert", "Run cell and insert below", M.Alt | K.Enter, () => keys.current.runAndInsert());
          bind("exit", "Leave edit mode", K.Escape, () => keys.current.exit(), "!suggestWidgetVisible && !findWidgetVisible && !parameterHintsVisible");
          bind("save", "Save notebook", M.CtrlCmd | K.KeyS, () => keys.current.save());
          bind("insertBelow", "Insert cell below", M.WinCtrl | M.Alt | K.KeyN, () => keys.current.insertBelow());
          bind("insertAbove", "Insert cell above", M.WinCtrl | M.Alt | K.KeyP, () => keys.current.insertAbove());
          bind("moveUp", "Move cell up", M.WinCtrl | M.Alt | K.UpArrow, () => keys.current.moveUp());
          bind("moveDown", "Move cell down", M.WinCtrl | M.Alt | K.DownArrow, () => keys.current.moveDown());
          bind("format", "Format SQL cell", M.CtrlCmd | M.Shift | K.KeyF, () => keys.current.format());
          bind("assist", "Generate with Vyx", M.CtrlCmd | K.KeyI, () => keys.current.assist(), "vyxAssist");
          // Quick actions in the editor's right-click menu; the context key hides them in markdown cells.
          assistKey.current = editor.createContextKey("vyxAssist", language !== "markdown");
          ([["sql", "Generate with Vyx"], ["explain", "Explain with Vyx"], ["fix", "Fix with Vyx"], ["optimize", "Optimize with Vyx"], ["comment", "Add comments with Vyx"]] as [AssistMode, string][])
            .forEach(([mode, label], i) => editor.addAction({ id: `notebook.vyx.${mode}`, label, precondition: "vyxAssist", contextMenuGroupId: "vyx", contextMenuOrder: i + 1, run: () => keys.current.assist(mode) }));
          editor.onDidFocusEditorText(() => focusRef.current());
          editor.onDidContentSizeChange((e) => setHeight(Math.max(20, e.contentHeight)));
          setHeight(Math.max(20, editor.getContentHeight()));
          onMount(editor);
          if (autoFocus) editor.focus();
        }}
        options={{
          readOnly: !editable,
          minimap: { enabled: false },
          fontSize: 13,
          lineHeight: 20,
          fontFamily: 'ui-monospace, "SF Mono", Menlo, monospace',
          scrollBeyondLastLine: false,
          automaticLayout: true,
          scrollbar: { vertical: "hidden", horizontal: "auto", alwaysConsumeMouseWheel: false, useShadows: false },
          overviewRulerLanes: 0,
          hideCursorInOverviewRuler: true,
          overviewRulerBorder: false,
          renderLineHighlight: "none",
          lineNumbers: lineNumbers ? "on" : "off",
          lineNumbersMinChars: 3,
          lineDecorationsWidth: 6,
          glyphMargin: false,
          folding: false,
          wordWrap: wordWrap ? "on" : "off",
          tabSize,
          insertSpaces: true,
          padding: { top: 0, bottom: 0 },
          contextmenu: true,
          quickSuggestions: { other: true, comments: false, strings: language === "sql" },
          suggestOnTriggerCharacters: true,
          fixedOverflowWidgets: true,
          renderWhitespace: "none",
          occurrencesHighlight: "off",
          matchBrackets: "near",
          scrollbarVerticalSize: 0,
        } as monaco.editor.IStandaloneEditorConstructionOptions}
      />
    </div>
  );
}
