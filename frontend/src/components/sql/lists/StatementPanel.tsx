// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import { useEffect, useState } from "react";
import { Copy, MoreVertical, Network, Play, X } from "lucide-react";
import LockedContent, { EncryptedLabel } from "@/components/ai-governance/LockedContent";
import { Badge, Button, IconButton, Menu, copyText } from "@/components/shell";
import { ExportMenu, readsRows } from "@/components/export";
import { aiSummary, formatDuration } from "../format";
import type { HistoryItem } from "../types";
import type { ExplainTarget } from "@/components/quality/explain/types";
import { Fact, Facts, PanelSection } from "./ListParts";

// The plan viewer bundles the graph libraries, so it loads only when Explain is opened.
const ExplainDialog = dynamic(() => import("@/components/quality/explain/ExplainDialog"), { ssr: false });

const clock = (iso: string) => new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", timeZoneName: "short" });

/** Full-height details drawer for one executed statement. */
export function StatementPanel({ item, onClose }: { item: HistoryItem; onClose: () => void }) {
  const [textOpen, setTextOpen] = useState(false);
  const [errorOpen, setErrorOpen] = useState(false);
  const [explainTarget, setExplainTarget] = useState<ExplainTarget | null>(null);
  useEffect(() => {
    // Escape closes the plan dialog first, not the drawer behind it
    const key = (e: KeyboardEvent) => { if (e.key === "Escape" && !explainTarget) onClose(); };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onClose, explainTarget]);

  const failed = item.status !== "FINISHED";
  const end = new Date(new Date(item.started_at).getTime() + item.duration_ms).toISOString();
  const statement = item.statement;
  const firstLine = statement === null ? "" : statement.trim().split("\n")[0];
  const shownError = item.error ? (errorOpen ? item.error : item.error.replace(/\s+/g, " ")) : "";

  return (
    <aside aria-label="Statement details" className="ls-pop fixed bottom-0 right-0 top-0 z-[60] flex w-[500px] max-w-full flex-col border-l border-[var(--line-strong)] bg-[var(--panel)] shadow-[var(--shadow-menu)]">
      <div className="min-h-0 flex-1 overflow-auto px-5 pb-4 pt-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <h2 className="text-[16px] font-semibold leading-6">Statement</h2>
            {item.status === "FAILED" ? <Badge tone="err" dot>Failed</Badge> : item.status === "CANCELED" ? <Badge tone="warn" dot>Canceled</Badge> : <Badge tone="ok" dot>Finished</Badge>}
          </div>
          <div className="-mr-1.5 flex items-center">
            {!failed && statement !== null && readsRows(statement) && <ExportMenu fileName={`query-${item.id.slice(0, 8)}`} subject="full result" full={{ statement, engine: item.engine, schema: item.schema_name }} />}
            <Menu align="end" items={[
              { label: "Copy statement", disabled: statement === null, onSelect: () => void copyText(statement ?? "", "SQL") },
              { label: "Copy statement ID", onSelect: () => void copyText(item.id, "Statement ID") },
              { label: "Open in SQL editor", href: statement === null ? undefined : `/sql?history=${item.id}`, disabled: statement === null },
            ]} trigger={<IconButton label="More actions" icon={<MoreVertical />} size="sm" />} />
            <IconButton label="Close details" icon={<X />} size="sm" onClick={onClose} />
          </div>
        </div>
        <div className="mt-1 text-[var(--muted)] [overflow-wrap:anywhere]">{item.user} on {item.engine}, run from {item.source}</div>

        <div className="mt-4 rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] p-3">
          <div className="flex items-center justify-between gap-2">
            <span className="mono min-w-0 truncate text-[12px] text-[var(--muted)]">ID {item.id}</span>
            <IconButton label="Copy statement ID" icon={<Copy />} size="sm" onClick={() => void copyText(item.id, "Statement ID")} />
          </div>
          {statement === null ? (
            <div className="mt-2 text-[12px] leading-[18px]"><EncryptedLabel label="Encrypted statement" /></div>
          ) : (
            <>
              {textOpen ? (
                <pre className="mono mt-2 max-h-[320px] overflow-auto whitespace-pre-wrap text-[12px] leading-[18px] [overflow-wrap:anywhere]">{statement}</pre>
              ) : (
                <div className="mono mt-2 truncate text-[12px] leading-[18px] text-[var(--accent-text)]">{firstLine}</div>
              )}
              <button type="button" onClick={() => setTextOpen(!textOpen)} className="mt-2 cursor-pointer text-[var(--link)] hover:underline">{textOpen ? "Hide query text" : "See query text"}</button>
            </>
          )}
        </div>

        {item.content_locked && <LockedContent className="mt-3" />}
        {item.error && (
          <div className="mt-3 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] p-3">
            <div className={`text-[var(--err)] [overflow-wrap:anywhere] ${errorOpen ? "mono max-h-[260px] overflow-auto whitespace-pre-wrap text-[12px]" : "line-clamp-2"}`}>{shownError}</div>
            <Button size="sm" className="mt-2" onClick={() => setErrorOpen(!errorOpen)}>{errorOpen ? "Hide error" : "See full error"}</Button>
          </div>
        )}

        {item.ai && (
          <div className="mt-3 text-[var(--muted)] [overflow-wrap:anywhere]">
            Document functions: {aiSummary(item.ai)}.{item.ai.first_error ? ` First error: ${item.ai.first_error}` : ""}
          </div>
        )}

        <PanelSection title="Wall-clock duration">
          <div className="flex items-end justify-between">
            <span className="text-[22px] font-semibold leading-7 tabular-nums">{formatDuration(item.duration_ms)}</span>
            <span className="text-[var(--muted)]">{item.status === "CANCELED" ? "until it was canceled" : failed ? "until it failed" : "to finish"}</span>
          </div>
          <div className="mt-2 h-1.5 rounded-full bg-[var(--surface-3)]"><div className={`h-1.5 rounded-full ${failed ? "bg-[var(--err)]" : "bg-[image:var(--grad-primary)]"}`} /></div>
          <div className="mt-3">
            <Facts labelWidth={100}>
              <Fact label="Started">{clock(item.started_at)}</Fact>
              <Fact label="Ended">{clock(end)}</Fact>
            </Facts>
          </div>
        </PanelSection>

        <PanelSection title="Source">
          <Facts labelWidth={100}>
            <Fact label="Run from">{item.source}</Fact>
            <Fact label="Compute">{item.engine}</Fact>
            {item.schema_name && <Fact label="Schema">{item.schema_name}</Fact>}
          </Facts>
        </PanelSection>

        <PanelSection title="Result">
          <Facts labelWidth={100}>
            <Fact label="Rows returned">{failed ? "-" : item.row_count.toLocaleString()}</Fact>
            {item.truncated && <Fact label="Limit">Truncated to the row limit</Fact>}
          </Facts>
        </PanelSection>
      </div>
      <div className="flex flex-col gap-2 border-t border-[var(--divider)] bg-[var(--surface-1)] p-4">
        {statement !== null && readsRows(statement) && (
          <Button icon={<Network />} className="w-full" onClick={() => setExplainTarget({ statement, engine: item.engine, schema: item.schema_name })}>Explain plan</Button>
        )}
        <Button variant="primary" icon={<Play />} href={statement === null ? undefined : `/sql?history=${item.id}`} disabled={statement === null} className="w-full">Open in SQL editor</Button>
      </div>
      {explainTarget && <ExplainDialog target={explainTarget} onClose={() => setExplainTarget(null)} />}
    </aside>
  );
}
