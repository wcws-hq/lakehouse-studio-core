// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Play } from "lucide-react";
import { Badge, Button, Dialog, TextArea } from "@/components/shell";
import { ErrorBox } from "@/components/ml/ui";
import { fmtMs } from "@/components/ai/gateway/ui";
import { pretty, skeleton } from "./schema";

export type CallOutcome = {
  ok: boolean;
  error: string | null;
  duration_ms: number;
  /** Result blocks to show, in order. Empty values are skipped. */
  sections: { label: string; value: unknown }[];
};

/** Test call dialog shared by MCP tools and skill tools: a JSON arguments editor prefilled from the input schema, a Run button and the outcome. */
export default function ToolCallDialog({ title, description, schema, run, onClose }: {
  title: string; description?: string; schema: Record<string, unknown>; run: (args: Record<string, unknown>) => Promise<CallOutcome>; onClose: () => void;
}) {
  const [text, setText] = useState(() => JSON.stringify(skeleton(schema), null, 2));
  const [busy, setBusy] = useState(false);
  const [parseError, setParseError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<CallOutcome | null>(null);

  async function go() {
    let args: unknown;
    try { args = JSON.parse(text || "{}"); } catch (e) { setParseError((e as Error).message); return; }
    if (args === null || typeof args !== "object" || Array.isArray(args)) { setParseError("Arguments must be a JSON object."); return; }
    setParseError(null);
    setError(null);
    setOutcome(null);
    setBusy(true);
    try { setOutcome(await run(args as Record<string, unknown>)); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  return (
    <Dialog title={title} description={description} onClose={onClose} width={680}
      footer={<><Button onClick={onClose}>Close</Button><Button variant="primary" icon={<Play />} loading={busy} onClick={go}>Run</Button></>}>
      <div className="space-y-3">
        <div>
          <div className="mb-1 font-semibold">Arguments (JSON)</div>
          <TextArea value={text} onChange={(e) => setText(e.target.value)} invalid={!!parseError} spellCheck={false} rows={8}
            className="mono text-[12px] leading-5" aria-label="Arguments as JSON" />
          {parseError && <div className="mt-1 text-[12px] text-[var(--err)]">{parseError}</div>}
        </div>
        {error && <ErrorBox>{error}</ErrorBox>}
        {outcome && (
          <div className="space-y-2">
            <div className="flex items-center gap-2">
              <Badge tone={outcome.ok ? "ok" : "err"} dot>{outcome.ok ? "Succeeded" : "Failed"}</Badge>
              <span className="text-[var(--muted)]">{fmtMs(outcome.duration_ms)}</span>
            </div>
            {outcome.error && <ErrorBox><span className="whitespace-pre-wrap break-words">{outcome.error}</span></ErrorBox>}
            {outcome.sections.filter((s) => s.value !== null && s.value !== undefined && s.value !== "").map((s) => (
              <div key={s.label}>
                <div className="mb-1 text-[12px] font-semibold text-[var(--muted)]">{s.label}</div>
                <pre className="mono max-h-64 overflow-auto whitespace-pre-wrap break-words rounded border border-[var(--border-soft)] bg-[var(--raised)] p-3 text-[12px] leading-5">{pretty(s.value)}</pre>
              </div>
            ))}
          </div>
        )}
      </div>
    </Dialog>
  );
}
