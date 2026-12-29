// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ComponentProps } from "react";
import { Check, ChevronDown, ChevronRight, CircleAlert } from "lucide-react";
import { Badge, Spinner, cx } from "@/components/shell";
import { fmtMs } from "../../gateway/ui";
import { jsonText } from "./config";

type Tone = ComponentProps<typeof Badge>["tone"];
const KIND: Record<string, { label: string; tone: Tone }> = {
  sql: { label: "SQL", tone: "info" }, mcp: { label: "MCP", tone: "cyan" }, vyx: { label: "Vyx", tone: "violet" },
  vector: { label: "Search", tone: "warn" }, skill: { label: "Skill", tone: "ok" },
};

function KindBadge({ kind }: { kind: string | undefined }) {
  if (!kind) return null;
  const k = KIND[kind] ?? { label: kind, tone: "neutral" as Tone };
  return <Badge tone={k.tone}>{k.label}</Badge>;
}

/** Monospace block for JSON, tool results and model text. */
export function Pre({ children, error, maxHeight = 240 }: { children: string; error?: boolean; maxHeight?: number }) {
  return (
    <pre style={{ maxHeight }} className={cx("mono overflow-auto whitespace-pre-wrap break-words rounded-lg border bg-[var(--surface-1)] p-2 text-[12px] leading-[18px]", error ? "border-[var(--err)] bg-[var(--err-bg)] text-[var(--err)]" : "border-[var(--divider)]")}>{children}</pre>
  );
}

/** One tool call: name, kind, source, duration and state in the header; arguments and the result preview when opened. */
export default function ToolCard({ tool, kind, source, args, result, error, durationMs, running, defaultOpen }:
  { tool: string; kind?: string; source?: string; args?: Record<string, unknown>; result?: string; error?: boolean; durationMs?: number; running?: boolean; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(!!defaultOpen);
  const hasArgs = !!args && Object.keys(args).length > 0;
  return (
    <div className={cx("rounded-lg border bg-[var(--surface-2)]", error ? "border-[var(--err)]" : "border-[var(--line)]")}>
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full min-w-0 items-center gap-2 px-3 py-2 text-left">
        {open ? <ChevronDown size={14} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={14} className="shrink-0 text-[var(--muted)]" />}
        <span className="mono truncate text-[12px] font-semibold">{tool}</span>
        <KindBadge kind={kind} />
        {source && <span className="min-w-0 truncate text-[12px] text-[var(--muted)]">{source}</span>}
        <span className="ml-auto flex shrink-0 items-center gap-2 text-[12px] text-[var(--muted)]">
          {durationMs !== undefined && <span>{fmtMs(durationMs)}</span>}
          {running ? <Spinner size={14} /> : error ? <span className="flex items-center gap-1 text-[var(--err)]"><CircleAlert size={14} />Error</span> : <Check size={14} className="text-[var(--ok)]" />}
        </span>
      </button>
      {open && (
        <div className="flex flex-col gap-2 border-t border-[var(--divider)] p-3">
          <div>
            <div className="mb-1 text-[12px] font-semibold text-[var(--muted)]">Arguments</div>
            <Pre>{hasArgs ? jsonText(args) : "No arguments"}</Pre>
          </div>
          <div>
            <div className="mb-1 text-[12px] font-semibold text-[var(--muted)]">{error ? "Error" : "Result"}</div>
            {running ? <div className="text-[var(--muted)]">Waiting for the result</div> : <Pre error={error}>{result || "Empty result"}</Pre>}
          </div>
        </div>
      )}
    </div>
  );
}
