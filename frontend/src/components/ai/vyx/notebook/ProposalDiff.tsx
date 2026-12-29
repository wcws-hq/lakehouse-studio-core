// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { DiffEditor } from "@monaco-editor/react";
import type * as monaco from "monaco-editor/esm/vs/editor/editor.api";
import { useRevealKey } from "@/components/editor/useRevealKey";

const MIN_HEIGHT = 40;
const MAX_HEIGHT = 360;
const LINE = 20;

/** Read-only inline comparison of the cell code (red) with the proposal (green). The cell itself is not touched until Accept. */
export default function ProposalDiff({ original, modified, language }: { original: string; modified: string; language: "python" | "sql" }) {
  const diff = useRef<monaco.editor.IStandaloneDiffEditor | null>(null);
  const reveal = useRevealKey();
  const [height, setHeight] = useState(Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, (modified.split("\n").length + original.split("\n").length) * LINE + 6)));
  // The wrapper would dispose the models while the widget still holds them (a console error), so the models are kept and disposed here after the widget is detached.
  useEffect(() => () => {
    const editor = diff.current;
    const models = editor?.getModel();
    editor?.setModel(null);
    models?.original.dispose();
    models?.modified.dispose();
  }, []);
  return (
    <div style={{ height }} className="overflow-hidden rounded border border-[var(--divider)]">
      <DiffEditor
        key={reveal}
        height={height}
        language={language}
        theme="lakehouse-notebook"
        original={original}
        modified={modified}
        loading={null}
        keepCurrentOriginalModel
        keepCurrentModifiedModel
        onMount={(editor) => {
          diff.current = editor;
          // Inline mode shows each removed line as a view zone, so the height is the new text plus every removed line.
          const fit = () => {
            const removed = (editor.getLineChanges() ?? []).reduce((n, c) => n + (c.originalEndLineNumber > 0 ? c.originalEndLineNumber - c.originalStartLineNumber + 1 : 0), 0);
            const lines = editor.getModifiedEditor().getModel()?.getLineCount() ?? 1;
            setHeight(Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, (lines + removed) * LINE + 6)));
          };
          editor.onDidUpdateDiff(fit);
          fit();
        }}
        options={{
          readOnly: true,
          originalEditable: false,
          renderSideBySide: false,
          renderOverviewRuler: false,
          ignoreTrimWhitespace: false,
          minimap: { enabled: false },
          fontSize: 13,
          lineHeight: LINE,
          fontFamily: 'ui-monospace, "SF Mono", Menlo, monospace',
          scrollBeyondLastLine: false,
          automaticLayout: true,
          lineNumbers: "off",
          folding: false,
          glyphMargin: false,
          lineDecorationsWidth: 6,
          contextmenu: false,
          scrollbar: { vertical: "auto", horizontal: "auto", alwaysConsumeMouseWheel: false, useShadows: false },
          padding: { top: 2, bottom: 2 },
        }}
      />
    </div>
  );
}
