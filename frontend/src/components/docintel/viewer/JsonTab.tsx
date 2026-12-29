// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { Copy, Download } from "lucide-react";
import { Button, copyText } from "@/components/shell";
import { CodeView } from "@/components/git/Monaco";
import { fmtBytes } from "../ui";
import { useViewer } from "./context";
import { saveAs } from "./model";

/** The parsed document exactly as the API returns it (`docintel.document/v1`), read only. The editor loads when this tab opens. */
export function JsonTab() {
  const { parsed, documentId, record } = useViewer();
  const text = useMemo(() => JSON.stringify(parsed, null, 2), [parsed]);
  const base = record.filename.replace(/\.[^.]+$/, "") || "document";
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
        <span className="font-mono text-[12px] text-[var(--muted)]">{parsed.schema_version}</span>
        <span className="text-[12px] text-[var(--faint)]">{fmtBytes(text.length)}</span>
        <div className="ml-auto flex items-center gap-2">
          <Button size="sm" icon={<Copy />} onClick={() => void copyText(text, "Document JSON")}>Copy</Button>
          <Button size="sm" icon={<Download />} onClick={() => saveAs(`${base}.json`, text, "application/json")}>Download</Button>
        </div>
      </div>
      <div className="min-h-0 flex-1">
        <CodeView path={`${documentId}.json`} modelKey={`docintel-document-${documentId}-${parsed.content_hash}`} value={text} readOnly language="json" />
      </div>
    </div>
  );
}
