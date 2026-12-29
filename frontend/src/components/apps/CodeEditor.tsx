// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef } from "react";
import Editor, { loader } from "@monaco-editor/react";
import { monacoOptions, useEditorPrefs } from "@/components/admin/prefs";
import { useRevealKey } from "@/components/editor/useRevealKey";
import * as monaco from "monaco-editor/esm/vs/editor/editor.api";
import "monaco-editor/esm/vs/editor/editor.all";
import "monaco-editor/esm/vs/basic-languages/python/python.contribution";
import "monaco-editor/esm/vs/basic-languages/javascript/javascript.contribution";
import "monaco-editor/esm/vs/basic-languages/html/html.contribution";
import "monaco-editor/esm/vs/basic-languages/css/css.contribution";
import "monaco-editor/esm/vs/basic-languages/markdown/markdown.contribution";
import "monaco-editor/esm/vs/basic-languages/yaml/yaml.contribution";
import "monaco-editor/esm/vs/basic-languages/ini/ini.contribution";
import "monaco-editor/esm/vs/basic-languages/shell/shell.contribution";
import "monaco-editor/esm/vs/basic-languages/sql/sql.contribution";

self.MonacoEnvironment = { getWorker: () => new Worker(new URL("monaco-editor/esm/vs/editor/editor.worker.js", import.meta.url)) };
loader.config({ monaco });

const LANGUAGES: Record<string, string> = {
  py: "python", js: "javascript", html: "html", css: "css", md: "markdown", yaml: "yaml", yml: "yaml", toml: "ini", ini: "ini", sh: "shell", sql: "sql",
};

function languageFor(path: string): string {
  const ext = path.includes(".") ? path.split(".").pop()!.toLowerCase() : "";
  return LANGUAGES[ext] ?? "plaintext";
}

/** The theme the page resolved before first paint (see the theme script in layout.tsx). */
const themeMode = () => (document.documentElement.dataset.theme === "light" ? "light" : "dark");

/** A CSS color as #rrggbb or #rrggbbaa, the only forms Monaco accepts. The stylesheet build shortens #000000 to #000 and tokens such as --selected are rgba(). */
function monacoColor(css: string): string {
  const ctx = document.createElement("canvas").getContext("2d");
  if (!ctx) return css;
  ctx.fillStyle = "#000000"; // an unparsable value leaves this in place
  ctx.fillStyle = css;
  const parsed = ctx.fillStyle; // "#rrggbb" when opaque, "rgba(r, g, b, a)" otherwise
  if (parsed.startsWith("#")) return parsed;
  const [r, g, b, a = 1] = (parsed.match(/[\d.]+/g) ?? ["0", "0", "0"]).map(Number);
  return `#${[r, g, b, Math.round(a * 255)].map((n) => n.toString(16).padStart(2, "0")).join("")}`;
}

/** A problem to underline: a 1-based line and the message shown on hover. */
export type EditorMarker = { line: number; message: string };

export default function CodeEditor({ path, value, onChange, onSave, readOnly, markers }: { path: string; value: string; onChange: (v: string) => void; onSave: () => void; readOnly?: boolean; markers?: EditorMarker[] }) {
  // The save keybinding is registered once, so it reads the latest handler through a ref.
  const save = useRef(onSave);
  useEffect(() => { save.current = onSave; });
  const [prefs] = useEditorPrefs();
  const reveal = useRevealKey();
  const mounted = useRef<{ editor: monaco.editor.IStandaloneCodeEditor; m: typeof monaco } | null>(null);
  useEffect(() => {
    const model = mounted.current?.editor.getModel();
    if (!mounted.current || !model) return;
    const { m } = mounted.current;
    m.editor.setModelMarkers(model, "problems", (markers ?? []).map((x) => ({
      severity: m.MarkerSeverity.Error, message: x.message, startLineNumber: x.line, endLineNumber: x.line, startColumn: 1, endColumn: model.getLineMaxColumn(Math.min(x.line, model.getLineCount())),
    })));
  }, [markers, path]);

  return (
    <Editor
      key={reveal}
      height="100%"
      path={path}
      language={languageFor(path)}
      value={value}
      theme={`apps-${themeMode()}`}
      onChange={(v) => onChange(v ?? "")}
      beforeMount={(m) => {
        const css = getComputedStyle(document.documentElement);
        const v = (name: string) => monacoColor(css.getPropertyValue(name).trim());
        m.editor.defineTheme(`apps-${themeMode()}`, {
          base: themeMode() === "light" ? "vs" : "vs-dark",
          inherit: true,
          rules: [],
          colors: {
            "editor.background": v("--bg"),
            "editor.lineHighlightBackground": v("--panel"),
            "editorLineNumber.foreground": v("--muted"),
            "editorGutter.background": v("--bg"),
            "editorWidget.background": v("--panel"),
            "editorSuggestWidget.background": v("--panel"),
            "editorSuggestWidget.border": v("--border"),
            "editorSuggestWidget.selectedBackground": v("--selected"),
            "editor.selectionBackground": v("--selected"),
            "editorCursor.foreground": v("--accent"),
          },
        });
      }}
      onMount={(editor, m) => {
        editor.addCommand(m.KeyMod.CtrlCmd | m.KeyCode.KeyS, () => save.current());
        mounted.current = { editor, m };
        editor.focus();
      }}
      options={{
        lineHeight: 22,
        fontFamily: 'ui-monospace, "SF Mono", Menlo, monospace',
        scrollBeyondLastLine: false,
        automaticLayout: true,
        padding: { top: 12 },
        readOnly,
        insertSpaces: true,
        ...monacoOptions(prefs),
      }}
    />
  );
}
