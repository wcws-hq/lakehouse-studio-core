// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useRef, useState } from "react";
import { api } from "@/app/lib";
import { streamSse } from "@/components/ai/sse";
import { agentPath } from "./config";
import type { AgentConfig, ChatTurn, Conversation, RunEvent } from "./types";

type Assistant = Extract<ChatTurn, { role: "assistant" }>;

/** What the hook hands to the run panel and the conversations tab. */
export type AgentChat = {
  turns: ChatTurn[]; conversationId: string | null; running: boolean;
  send: (message: string) => Promise<void>; stop: () => void; reset: () => void; open: (id: string) => Promise<void>;
};

function blankAssistant(json: boolean): Assistant {
  return { role: "assistant", parts: [], final: null, running: true, json, error: null, status: null, usage: null, traceExperiment: null, runId: null, durationMs: null };
}

/** Folds one stream event into the assistant turn that is being built. */
function apply(t: Assistant, e: RunEvent): Assistant {
  switch (e.type) {
    case "start":
      return { ...t, runId: e.run_id };
    case "text": {
      const last = t.parts[t.parts.length - 1];
      if (last?.kind === "text") return { ...t, parts: [...t.parts.slice(0, -1), { kind: "text", text: last.text + e.delta }] };
      return { ...t, parts: [...t.parts, { kind: "text", text: e.delta }] };
    }
    case "tool_call":
      return { ...t, parts: [...t.parts, { kind: "tool", call: { id: e.id, tool: e.tool, kind: e.kind, source: e.source, args: e.args, result: null } }] };
    case "tool_result":
      return { ...t, parts: t.parts.map((p) => (p.kind === "tool" && p.call.id === e.id ? { ...p, call: { ...p.call, result: { text: e.result, error: e.error, duration_ms: e.duration_ms } } } : p)) };
    case "usage":
      return { ...t, usage: { input_tokens: e.input_tokens, output_tokens: e.output_tokens, requests: e.requests, cost: null } };
    case "final":
      return { ...t, final: { output: e.output, text: e.text } };
    case "done":
      return { ...t, running: false, status: e.status, error: e.error, usage: e.usage, traceExperiment: e.experiment_id, runId: e.run_id, durationMs: e.duration_ms };
  }
}

/**
 * Chat state of the agent page. It lives above the tabs so a running stream and the conversation survive switching tabs.
 * `getConfig` returns the current unsaved draft (without the name) or null when the draft is not valid yet.
 */
export function useAgentChat(name: string | null, getConfig: () => Omit<AgentConfig, "name"> | null): AgentChat {
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const abort = useRef<AbortController | null>(null);

  const patchLast = useCallback((fn: (t: Assistant) => Assistant) => {
    setTurns((all) => {
      const last = all[all.length - 1];
      return last?.role === "assistant" ? [...all.slice(0, -1), fn(last)] : all;
    });
  }, []);

  const send = useCallback(async (message: string) => {
    const config = getConfig();
    if (!name || !config || !message.trim()) return;
    const ctl = new AbortController();
    abort.current = ctl;
    setRunning(true);
    setTurns((all) => [...all, { role: "user", text: message }, blankAssistant(config.output.type === "json")]);
    try {
      await streamSse<RunEvent>(`${agentPath(name)}/run`, { message, conversation_id: conversationId, config }, (e) => {
        if (abort.current !== ctl) return;
        if (e.type === "start") setConversationId(e.conversation_id);
        patchLast((t) => apply(t, e));
      }, ctl.signal);
      if (abort.current === ctl) patchLast((t) => (t.running ? { ...t, running: false, status: "error", error: "The stream ended before the run finished" } : t));
    } catch (e) {
      const err = e as Error;
      if (abort.current !== ctl) return;
      if (err.name === "AbortError") patchLast((t) => ({ ...t, running: false, status: "stopped" }));
      else patchLast((t) => ({ ...t, running: false, status: "error", error: err.message }));
    } finally {
      // A reset or an opened conversation replaces the controller; only the run that still owns it clears the busy flag.
      if (abort.current === ctl) { abort.current = null; setRunning(false); }
    }
  }, [name, getConfig, conversationId, patchLast]);

  const stop = useCallback(() => abort.current?.abort(), []);

  const reset = useCallback(() => {
    abort.current?.abort();
    abort.current = null;
    setRunning(false);
    setTurns([]);
    setConversationId(null);
  }, []);

  /** Loads a stored conversation so the next message continues it. */
  const open = useCallback(async (id: string) => {
    const c = await api<Conversation>(`/api/agents/conversations/${encodeURIComponent(id)}`);
    abort.current?.abort();
    abort.current = null;
    setRunning(false);
    setConversationId(c.id);
    setTurns(c.messages.map((m): ChatTurn => (m.role === "user"
      ? { role: "user", text: m.content }
      : { ...blankAssistant(false), running: false, status: "ok", parts: [{ kind: "text", text: m.content }], runId: m.run_id })));
  }, []);

  return { turns, conversationId, running, send, stop, reset, open };
}
