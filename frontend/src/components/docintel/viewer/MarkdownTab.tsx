// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ChevronDown, Copy, Download, FileText } from "lucide-react";
import { SAFE_MARKDOWN } from "@/components/ai/Markdown";
import { Button, EmptyState, Menu, copyText, toast } from "@/components/shell";
import { Segmented } from "@/components/ml/ui";
import "@/components/learn/learn.css";
import { fetchText } from "../api";
import { LoadError, PaneSkeleton } from "../ui";
import { useViewer } from "./context";
import { useResource } from "./data";
import { saveAs } from "./model";

/** The text of the document as markdown, rendered or raw, with copy and download of the markdown and of the plain text. */
export function MarkdownTab() {
  const { documentId, record } = useViewer();
  const id = encodeURIComponent(documentId);
  const md = useResource<string>(`/api/docintel/documents/${id}/markdown`, true);
  const [view, setView] = useState<"rendered" | "raw">("rendered");
  const base = record.filename.replace(/\.[^.]+$/, "") || "document";

  const plain = async (action: "copy" | "download") => {
    try {
      const text = await fetchText(`/api/docintel/documents/${id}/text`);
      if (action === "copy") await copyText(text, "Plain text");
      else { saveAs(`${base}.txt`, text, "text/plain"); toast.success("Plain text downloaded"); }
    } catch (e) {
      toast.error(e);
    }
  };

  if (md.error && md.data === null) return <LoadError title="The markdown could not be loaded" message={md.error} onRetry={md.reload} compact />;
  if (md.data === null) return <PaneSkeleton rows={8} className="p-4" />;
  const text = md.data;
  if (!text.trim()) return <EmptyState compact icon={<FileText size={32} className="text-[var(--faint)]" />} title="This document has no text" description="Nothing was read from its pages. Re-parse it with OCR from the History tab if it is a scan." />;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
        <Segmented value={view} onChange={setView} options={[{ value: "rendered", label: "Rendered" }, { value: "raw", label: "Raw" }]} />
        <div className="ml-auto flex items-center gap-2">
          <Menu align="end" trigger={<Button size="sm" icon={<Copy />} iconRight={<ChevronDown />}>Copy</Button>} items={[
            { label: "Copy markdown", onSelect: () => void copyText(text, "Markdown") },
            { label: "Copy plain text", onSelect: () => void plain("copy") },
          ]} />
          <Menu align="end" trigger={<Button size="sm" icon={<Download />} iconRight={<ChevronDown />}>Download</Button>} items={[
            { label: "Markdown (.md)", onSelect: () => { saveAs(`${base}.md`, text, "text/markdown"); toast.success("Markdown downloaded"); } },
            { label: "Plain text (.txt)", onSelect: () => void plain("download") },
          ]} />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-4">
        {view === "rendered" ? (
          <div className="learn-md">
            <ReactMarkdown remarkPlugins={[remarkGfm]} components={{ ...SAFE_MARKDOWN, table: ({ children }) => <div className="table-wrap"><table>{children}</table></div> }}>{text}</ReactMarkdown>
          </div>
        ) : (
          <pre className="whitespace-pre-wrap break-words font-mono text-[12px] leading-5">{text}</pre>
        )}
      </div>
    </div>
  );
}
