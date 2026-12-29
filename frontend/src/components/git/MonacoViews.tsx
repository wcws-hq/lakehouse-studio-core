// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef } from "react";
import Editor, { DiffEditor, loader } from "@monaco-editor/react";
import * as monaco from "monaco-editor/esm/vs/editor/editor.api";
import "monaco-editor/esm/vs/editor/editor.all";
import "monaco-editor/esm/vs/basic-languages/python/python.contribution";
import "monaco-editor/esm/vs/basic-languages/sql/sql.contribution";
import "monaco-editor/esm/vs/basic-languages/javascript/javascript.contribution";
import "monaco-editor/esm/vs/basic-languages/typescript/typescript.contribution";
import "monaco-editor/esm/vs/basic-languages/html/html.contribution";
import "monaco-editor/esm/vs/basic-languages/css/css.contribution";
import "monaco-editor/esm/vs/basic-languages/markdown/markdown.contribution";
import "monaco-editor/esm/vs/basic-languages/yaml/yaml.contribution";
import "monaco-editor/esm/vs/basic-languages/ini/ini.contribution";
import "monaco-editor/esm/vs/basic-languages/shell/shell.contribution";
import "monaco-editor/esm/vs/basic-languages/xml/xml.contribution";
import { monacoOptions, useEditorPrefs } from "@/components/admin/prefs";
import { useLakehouseTheme } from "@/components/editor/monacoTheme";

self.MonacoEnvironment = { getWorker: () => new Worker(new URL("monaco-editor/esm/vs/editor/editor.worker.js", import.meta.url)) };
loader.config({ monaco });

// JSON highlighting without the JSON language service (which would need its own worker): a small Monarch grammar.
if (!monaco.languages.getLanguages().some((l) => l.id === "json")) {
  monaco.languages.register({ id: "json", extensions: [".json"] });
  monaco.languages.setMonarchTokensProvider("json", {
    tokenizer: {
      root: [
        [/"(?:[^"\\]|\\.)*"(?=\s*:)/, "type"],
        [/"(?:[^"\\]|\\.)*"/, "string"],
        [/-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/, "number"],
        [/\b(?:true|false|null)\b/, "keyword"],
        [/[{}[\],:]/, "delimiter"],
      ],
    },
  });
}

const LANGUAGES: Record<string, string> = {
  py: "python", sql: "sql", json: "json", js: "javascript", mjs: "javascript", ts: "typescript", tsx: "typescript", jsx: "javascript", html: "html", css: "css",
  md: "markdown", yaml: "yaml", yml: "yaml", toml: "ini", ini: "ini", cfg: "ini", sh: "shell", xml: "xml",
};

export function languageFor(path: string): string {
  const ext = path.includes(".") ? path.split(".").pop()!.toLowerCase() : "";
  return LANGUAGES[ext] ?? "plaintext";
}

const FONT = 'ui-monospace, "SF Mono", Menlo, monospace';

/** Read-only side by side comparison. `path` keeps the models of different files apart. */
export function DiffView({ original, modified, path, modelKey }: { original: string; modified: string; path: string; modelKey: string }) {
  const [prefs] = useEditorPrefs();
  const theme = useLakehouseTheme(monaco);
  return (
    <DiffEditor height="100%" theme={theme} language={languageFor(path)} original={original} modified={modified}
      originalModelPath={`git-diff://${modelKey}/original/${path}`} modifiedModelPath={`git-diff://${modelKey}/modified/${path}`}
      keepCurrentOriginalModel keepCurrentModifiedModel
      options={{ ...monacoOptions(prefs), readOnly: true, originalEditable: false, renderSideBySide: true, fontFamily: FONT, lineHeight: 20, scrollBeyondLastLine: false, automaticLayout: true, padding: { top: 4 } }} />
  );
}

export function CodeView({ path, modelKey, value, onChange, onSave, readOnly, language }:
  { path: string; modelKey: string; value: string; onChange?: (v: string) => void; onSave?: () => void; readOnly?: boolean; language?: string }) {
  const [prefs] = useEditorPrefs();
  const theme = useLakehouseTheme(monaco);
  // The save keybinding is registered once, so it reads the latest handler through a ref.
  const save = useRef(onSave);
  useEffect(() => { save.current = onSave; });
  return (
    <Editor height="100%" theme={theme} path={`git-file://${modelKey}/${path}`} language={language ?? languageFor(path)} value={value}
      onChange={(v) => onChange?.(v ?? "")}
      onMount={(editor, m) => { editor.addCommand(m.KeyMod.CtrlCmd | m.KeyCode.KeyS, () => save.current?.()); }}
      options={{ ...monacoOptions(prefs), readOnly, fontFamily: FONT, lineHeight: 20, scrollBeyondLastLine: false, automaticLayout: true, padding: { top: 4 }, insertSpaces: true }} />
  );
}
