// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Copy, Sparkles, User, Wrench } from "lucide-react";
import { Badge, Button, IconButton, IconTile, Spinner, TextArea, copyText, cx, type Hue } from "@/components/shell";
import { fmtMs } from "@/components/admin/ui";
import Markdown from "../Markdown";
import { pendingCalls, type PMessage, type ToolCall } from "./types";

export type Live = { text: string; used: string | null; streaming: boolean };

const ROLE: Record<PMessage["role"], { hue: Hue; icon: React.ReactNode }> = {
  user: { hue: "blue", icon: <User /> },
  assistant: { hue: "violet", icon: <Sparkles /> },
  tool: { hue: "amber", icon: <Wrench /> },
};

function CopyButton({ text }: { text: string }) {
  return (
    <IconButton size="sm" label="Copy" icon={<Copy />} className="opacity-0 group-hover:opacity-100 focus:opacity-100"
      onClick={() => { void copyText(text, "Message"); }} />
  );
}

function prettyArgs(args: string): string {
  try { return JSON.stringify(JSON.parse(args), null, 2); } catch { return args; }
}

function CallCard({ call, answered }: { call: ToolCall; answered: boolean }) {
  return (
    <div className="rounded-lg border border-[var(--accent-2-line)] bg-[var(--accent-2-bg)] p-3">
      <div className="flex items-center gap-2 text-[12px] text-[var(--muted)]"><Wrench size={12} />Tool call{!answered && <Badge tone="warn">Waiting for a result</Badge>}</div>
      <div className="mono mt-1 font-semibold">{call.function.name}</div>
      <pre className="mono mt-1 max-h-[160px] overflow-auto whitespace-pre-wrap break-words text-[12px] leading-4">{prettyArgs(call.function.arguments)}</pre>
    </div>
  );
}

function Stats({ m }: { m: PMessage }) {
  const u = m.usage;
  if (!u) return null;
  return (
    <span className="text-[12px] text-[var(--muted)]">
      {m.model && <>{m.model} &middot; </>}{u.total_tokens ? `${u.total_tokens} tokens` : "tokens not reported"}{u.latency_ms != null && <> &middot; {fmtMs(u.latency_ms)}</>}
    </span>
  );
}

function ErrorLine({ error }: { error: string }) {
  return <div className={cx("text-[13px]", error === "Stopped" ? "text-[var(--muted)]" : "text-[var(--err)]")}>{error === "Stopped" ? "Stopped before the reply finished" : error}</div>;
}

function ResultForm({ calls, disabled, onSubmit }: { calls: ToolCall[]; disabled: boolean; onSubmit: (r: { tool_call_id: string; content: string }[]) => void }) {
  const [values, setValues] = useState<Record<string, string>>({});
  const ready = calls.every((c) => (values[c.id] ?? "").trim());
  return (
    <div className="flex flex-col gap-2 rounded-xl border border-[var(--accent-line)] bg-[var(--accent-bg)] p-3">
      <div className="text-[var(--muted)]">The model called a function you defined. Lakehouse Studio does not run it. Enter what it returned and the model will continue.</div>
      {calls.map((c) => (
        <label key={c.id} className="flex flex-col gap-1">
          <span className="font-semibold">Result of <span className="mono">{c.function.name}</span></span>
          <TextArea rows={2} value={values[c.id] ?? ""} onChange={(e) => setValues((v) => ({ ...v, [c.id]: e.target.value }))} disabled={disabled} placeholder="Tool output" />
        </label>
      ))}
      <div><Button variant="primary" disabled={!ready || disabled} onClick={() => onSubmit(calls.map((c) => ({ tool_call_id: c.id, content: values[c.id].trim() })))}>Send result</Button></div>
    </div>
  );
}

function Turn({ role, label, actions, children }: { role: PMessage["role"]; label: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="group grid grid-cols-[24px_minmax(0,1fr)] gap-x-3">
      <IconTile icon={ROLE[role].icon} hue={ROLE[role].hue} size="sm" className="mt-0.5" />
      <div className="flex min-w-0 flex-col gap-1.5">
        <div className="flex min-h-6 items-center justify-between gap-2"><span className="font-semibold">{label}</span>{actions}</div>
        {children}
      </div>
    </div>
  );
}

/** One panel's conversation: stored messages, the reply being written, and the form for results of the user's own functions. */
export default function Messages({ messages, live, busy, error, onResults }:
  { messages: PMessage[]; live: Live | undefined; busy: boolean; error: string | null; onResults: (r: { tool_call_id: string; content: string }[]) => void }) {
  const names = new Map(messages.flatMap((m) => (m.tool_calls ?? []).map((c) => [c.id, c.function.name] as const)));
  const answered = new Set(messages.filter((m) => m.role === "tool").map((m) => m.tool_call_id));
  const pending = pendingCalls(messages);
  return (
    <div className="mx-auto flex w-full max-w-[920px] flex-col gap-5 py-4">
      {messages.map((m) => (
        <Turn key={m.id} role={m.role} actions={m.content ? <CopyButton text={m.content} /> : undefined}
          label={m.role === "user" ? "You" : m.role === "tool" ? `Tool result: ${names.get(m.tool_call_id ?? "") ?? "tool"}` : "Assistant"}>
          {m.role === "user" && <div className="whitespace-pre-wrap rounded-xl border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 py-2 [overflow-wrap:anywhere]">{m.content}</div>}
          {m.role === "tool" && <pre className="mono max-h-[200px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-[12px] leading-4">{m.content}</pre>}
          {m.role === "assistant" && (
            <>
              {m.content && <Markdown>{m.content}</Markdown>}
              {m.tool_calls?.map((c) => <CallCard key={c.id} call={c} answered={answered.has(c.id)} />)}
              {m.error && <ErrorLine error={m.error} />}
              <Stats m={m} />
            </>
          )}
        </Turn>
      ))}
      {live?.streaming && (
        <Turn role="assistant" label={<>Assistant{live.used ? <span className="ml-2 font-normal text-[var(--muted)]">{live.used}</span> : null}</>}>
          {live.text ? (
            <div><Markdown>{live.text}</Markdown><span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse rounded-sm bg-[var(--accent)] align-middle" /></div>
          ) : <span className="inline-flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Thinking...</span>}
        </Turn>
      )}
      {pending.length > 0 && !live?.streaming && <ResultForm key={pending.map((c) => c.id).join()} calls={pending.filter((c) => c.function.name)} disabled={busy} onSubmit={onResults} />}
      {error && <div role="alert" className="rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)] [overflow-wrap:anywhere]">{error}</div>}
    </div>
  );
}
