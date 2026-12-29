// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { DiffEditor } from "@monaco-editor/react";
import { EDITOR_FONT, EDITOR_PADDING_TOP, useEditorTheme } from "./MonacoEditor";
import { useRevealKey } from "@/components/editor/useRevealKey";

/** Side by side comparison of an older statement (left) with the one in the editor (right). */
export default function VersionDiff({ original, modified }: { original: string; modified: string }) {
  const theme = useEditorTheme();
  const reveal = useRevealKey();
  return (
    <DiffEditor key={reveal} height="100%" language="sql" theme={theme} original={original} modified={modified}
      options={{ readOnly: true, renderSideBySide: true, minimap: { enabled: false }, fontSize: 13, lineHeight: 20, fontFamily: EDITOR_FONT, scrollBeyondLastLine: false, automaticLayout: true, padding: { top: EDITOR_PADDING_TOP } }} />
  );
}
