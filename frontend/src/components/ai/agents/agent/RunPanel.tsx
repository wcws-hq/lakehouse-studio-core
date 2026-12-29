// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ArrowUp, MessageSquarePlus, Play, Square } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, IconTile, Spinner, TextArea } from "@/components/shell";
import Markdown from "@/components/ai/Markdown";
import { fmtMs } from "../../gateway/ui";
import ToolCard, { Pre } from "./ToolCard";
import { fmtCost, fmtTokens, jsonText, statusLabel, statusTone, traceHref } from "./config";
import type { AgentChat } from "./useAgentChat";
import type { ChatTurn } from "./types";

type Assistant = Extract<ChatTurn, { role: "assistant" }>;

function UsageLine({ turn, onOpenRun }: { turn: Assistant; onOpenRun: (runId: string) => void }) {
  const u = turn.usage;
  if (!u && !turn.status) return null;
  const bits: string[] = [];
  if (u) bits.push(`${fmtTokens(u.input_tokens)} in`, `${fmtTokens(u.output_tokens)} out`, `${u.requests} model request${u.requests === 1 ? "" : "s"}`);
  if (u?.cost != null) bits.push(fmtCost(u.cost));
  if (turn.durationMs != null) bits.push(fmtMs(turn.durationMs));
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-[var(--muted)]">
      {turn.status && !turn.running && turn.status !== "ok" && <Badge tone={statusTone(turn.status)}>{statusLabel(turn.status)}</Badge>}
      {bits.length > 0 && <span>{bits.join(" · ")}</span>}
      {turn.runId && !turn.running && <button type="button" onClick={() => onOpenRun(turn.runId!)} className="text-[var(--link)] hover:underline">Run details</button>}
      {turn.traceExperiment && <Link href={traceHref(turn.traceExperiment)} className="text-[var(--link)] hover:underline">MLflow trace</Link>}
    </div>
  );
}

function AssistantTurn({ turn, onOpenRun }: { turn: Assistant; onOpenRun: (runId: string) => void }) {
  const lastTool = turn.parts.map((p) => p.kind).lastIndexOf("tool");
  // With JSON output the streamed text is the raw JSON; the parsed answer replaces it after the last tool call.
  const parts = turn.final && turn.json ? turn.parts.filter((p, i) => p.kind === "tool" || i < lastTool) : turn.parts;
  const tailText = turn.parts.slice(lastTool + 1).some((p) => p.kind === "text");
  return (
    <div className="flex flex-col gap-2">
      {parts.map((p, i) => p.kind === "tool" ? (
        <ToolCard key={p.call.id} tool={p.call.tool} kind={p.call.kind} source={p.call.source} args={p.call.args}
          result={p.call.result?.text} error={p.call.result?.error} durationMs={p.call.result?.duration_ms} running={!p.call.result && turn.running} />
      ) : (
        <Markdown key={i}>{p.text}</Markdown>
      ))}
      {turn.final && turn.json && <Pre maxHeight={420}>{jsonText(turn.final.output)}</Pre>}
      {turn.final && !turn.json && !tailText && turn.final.text && <Markdown>{turn.final.text}</Markdown>}
      {turn.running && turn.parts.length === 0 && <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Working</div>}
      {turn.error && <div role="alert" className="rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{turn.error}</div>}
      <UsageLine turn={turn} onOpenRun={onOpenRun} />
    </div>
  );
}

/** Chat with the agent: sends the unsaved draft, shows the tool trace as it streams. */
export default function RunPanel({ chat, blocked, onOpenRun }: { chat: AgentChat; blocked: string | null; onOpenRun: (runId: string) => void }) {
  const [text, setText] = useState("");
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [chat.turns]);

  function submit() {
    if (!text.trim() || chat.running || blocked) return;
    const message = text;
    setText("");
    void chat.send(message);
  }

  return (
    <div className="flex h-full min-h-0 flex-col rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <div className="flex h-11 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
        <IconTile icon={<Play />} hue="emerald" size="sm" />
        <span className="font-semibold">Run</span>
        <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--muted)]">Uses the configuration on the left, including edits you have not saved</span>
        <Button size="sm" icon={<MessageSquarePlus />} onClick={chat.reset} disabled={chat.turns.length === 0 && !chat.conversationId}>New conversation</Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-4">
        {chat.turns.length === 0 ? (
          <EmptyState art="chart" compact title="Ask the agent something" description="Each tool call shows up here as it happens. Turn on memory in the configuration to keep the conversation between messages." />
        ) : (
          <div className="flex flex-col gap-4">
            {chat.turns.map((t, i) => t.role === "user" ? (
              <div key={i} className="ml-auto max-w-[85%] whitespace-pre-wrap break-words rounded-xl border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 py-2">{t.text}</div>
            ) : (
              <AssistantTurn key={i} turn={t} onOpenRun={onOpenRun} />
            ))}
          </div>
        )}
        <div ref={end} />
      </div>
      <div className="shrink-0 border-t border-[var(--divider)] p-3">
        {blocked && <div className="mb-2 text-[12px] text-[var(--warn)]">{blocked}</div>}
        <div className="flex items-end gap-2">
          <TextArea value={text} rows={2} aria-label="Message" placeholder="Send a message" disabled={!!blocked} className="max-h-40 min-h-[56px] flex-1"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }} />
          {chat.running
            ? <Button variant="danger" icon={<Square />} onClick={chat.stop}>Stop</Button>
            : <IconButton label="Send" icon={<ArrowUp />} onClick={submit} disabled={!text.trim() || !!blocked} className="ls-primary border border-transparent text-[var(--on-grad)] hover:text-[var(--on-grad)] disabled:text-[var(--faint)]" />}
        </div>
      </div>
    </div>
  );
}
