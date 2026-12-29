// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import Editor, { loader } from "@monaco-editor/react";
import * as monaco from "monaco-editor/esm/vs/editor/editor.api";
import "monaco-editor/esm/vs/editor/editor.all";
import { useLakehouseTheme } from "@/components/editor/monacoTheme";
import { cx } from "@/components/shell";
import { EXPR_LANGUAGE, bindSource, registerExpressionLanguage, type ExprSource } from "./expressionLanguage";

self.MonacoEnvironment = { getWorker: () => new Worker(new URL("monaco-editor/esm/vs/editor/editor.worker.js", import.meta.url)) };
loader.config({ monaco });
registerExpressionLanguage(monaco);

const FONT = 'ui-monospace, "SF Mono", Menlo, monospace';
const LINE = 20;
const PADDING = 6;
const MIN_HEIGHT = LINE + 2 * PADDING;
const MAX_HEIGHT = 6 * LINE + 2 * PADDING;
const OWNER = "docintel-expression";

export type ExpressionProblem = { message: string; line: number; column: number };

export type ExpressionEditorProps = {
  /** Identity of the editor (its model path); stable for the life of a rule card. */
  modelId: string;
  value: string;
  onChange: (value: string) => void;
  readOnly?: boolean;
  /** Accessible name of the text box. */
  label: string;
  placeholder?: string;
  /** What completion and hover know about the project. */
  source: ExprSource;
  /** The syntax error of the current text, drawn as a squiggle at its position. */
  problem: ExpressionProblem | null;
  invalid?: boolean;
};

/**
 * A compact Monaco editor for one decision expression: the lakehouse theme, no gutter, wrapping lines, a height that follows the text up to six
 * lines, completion for variables, functions, schema fields and labels, hover help, and error squiggles from the server's check.
 */
export default function ExpressionEditorImpl({ modelId, value, onChange, readOnly, label, placeholder, source, problem, invalid }: ExpressionEditorProps) {
  const theme = useLakehouseTheme(monaco);
  const path = `docintel-expr://${modelId}`;
  const sourceRef = useRef(source);
  useEffect(() => { sourceRef.current = source; });
  const [editor, setEditor] = useState<monaco.editor.IStandaloneCodeEditor | null>(null);
  const [height, setHeight] = useState(MIN_HEIGHT);

  useEffect(() => bindSource(monaco.Uri.parse(path).toString(), () => sourceRef.current), [path]);

  useEffect(() => {
    const model = editor?.getModel();
    if (!model) return;
    if (!problem) { monaco.editor.setModelMarkers(model, OWNER, []); return; }
    const line = Math.min(Math.max(problem.line, 1), model.getLineCount());
    const max = model.getLineMaxColumn(line);
    const column = Math.min(Math.max(problem.column, 1), max);
    const word = model.getWordAtPosition({ lineNumber: line, column });
    monaco.editor.setModelMarkers(model, OWNER, [{
      severity: monaco.MarkerSeverity.Error, message: problem.message, startLineNumber: line, endLineNumber: line,
      startColumn: word?.startColumn ?? Math.max(1, Math.min(column, max - 1)), endColumn: word?.endColumn ?? max,
    }]);
  }, [editor, problem]);

  return (
    <div className={cx("overflow-hidden rounded border bg-[var(--bg)] transition-[border-color,box-shadow]",
      invalid ? "border-[var(--err)] focus-within:shadow-[0_0_0_3px_var(--ring-err)]" : "border-[var(--control-border)] hover:border-[var(--muted)] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)] focus-within:hover:border-[var(--accent)]",
      readOnly && "opacity-70")}>
      <Editor height={height} theme={theme} path={path} language={EXPR_LANGUAGE} value={value} onChange={(v) => onChange(v ?? "")}
        onMount={(ed) => {
          const fit = () => setHeight(Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, ed.getContentHeight())));
          ed.onDidContentSizeChange(fit);
          fit();
          setEditor(ed);
        }}
        options={{
          readOnly, ariaLabel: label, placeholder, fontFamily: FONT, fontSize: 13, lineHeight: LINE, lineNumbers: "off", lineNumbersMinChars: 0, glyphMargin: false, folding: false,
          lineDecorationsWidth: 8, minimap: { enabled: false }, overviewRulerLanes: 0, overviewRulerBorder: false, hideCursorInOverviewRuler: true, scrollBeyondLastLine: false,
          renderLineHighlight: "none", wordWrap: "on", scrollbar: { vertical: "auto", horizontal: "hidden", alwaysConsumeMouseWheel: false }, padding: { top: PADDING, bottom: PADDING },
          automaticLayout: true, fixedOverflowWidgets: true, tabFocusMode: true, occurrencesHighlight: "off", selectionHighlight: false, matchBrackets: "near",
          quickSuggestions: { other: true, comments: false, strings: true }, suggestOnTriggerCharacters: true, fontLigatures: false,
        }} />
    </div>
  );
}
