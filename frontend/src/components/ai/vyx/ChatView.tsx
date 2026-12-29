// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowUp, Brain, Check, Database, Sparkles, Square, Zap } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import LockedContent, { ERASED_STATUS } from "@/components/ai-governance/LockedContent";
import { VyxMark } from "@/components/auth/BrandMark";
import { Badge, IconButton, IconTile, Spinner, cx } from "@/components/shell";
import { ErrorBanner } from "@/components/admin/ui";
import SetupState from "../SetupState";
import { streamSse } from "../sse";
import { useAiStatus } from "../useAiStatus";
import MessageView from "./MessageView";
import type { VyxConversation, VyxMessage, VyxSpace } from "./types";

type StreamEvent =
  | { type: "conversation"; conversation: VyxConversation }
  | { type: "step"; step: string; label: string }
  | { type: "message"; message: VyxMessage };

type Props = {
  space: VyxSpace;
  conversationId: string | null;
  onConversation: (id: string | null) => void;
  onConversationsChanged: () => void;
  onSpaceChange: (s: VyxSpace) => void;
  /** Bumped by the page when the user starts a new chat, so a half-typed question is cleared. */
  resetKey: number;
  /** A question to start with (the knowledge graph's "Ask Vyx about this" link); used once, until the user starts a new chat. */
  prefill?: string | null;
};

const BUBBLE = "max-w-[80%] whitespace-pre-wrap break-words rounded-2xl rounded-br-sm border border-[var(--accent-line)] bg-[var(--accent-bg)] px-4 py-2";

export default function ChatView({ space, conversationId, onConversation, onConversationsChanged, onSpaceChange, resetKey, prefill }: Props) {
  const status = useAiStatus();
  const [messages, setMessages] = useState<VyxMessage[]>([]);
  const [question, setQuestion] = useState(prefill ?? "");
  /** Fast skips the extra model calls and answers sooner; Deep is the full pipeline. Chosen per question and kept while this page is open. */
  const [mode, setMode] = useState<"fast" | "deep">("deep");
  const initial = useRef(prefill ?? "");
  const [asking, setAsking] = useState<{ question: string; steps: string[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  /** Someone else's conversation, opened from monitoring: it can be read but not continued. */
  const [readonly, setReadonly] = useState(false);
  const [erased, setErased] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const abort = useRef<AbortController | null>(null);
  const inflight = useRef(false);
  const loadedFor = useRef<string | null>(null);
  /** The conversation the running answer belongs to, known once the server has opened it. */
  const askingCid = useRef<string | null>(null);

  useEffect(() => { bottom.current?.scrollIntoView({ block: "end" }); }, [messages, asking]);

  useEffect(() => {
    if (conversationId === loadedFor.current) return;
    loadedFor.current = conversationId;
    abort.current?.abort(); // the user moved to another chat: stop following the running answer (the server finishes it and saves it in its own chat)
    setError(null);
    setReadonly(false);
    setErased(false);
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (!conversationId) { setMessages([]); return; }
    setLoading(true);
    api<{ messages: VyxMessage[]; readonly: boolean }>(`/api/vyx/conversations/${conversationId}`)
      .then((r) => { if (loadedFor.current === conversationId) { setMessages(r.messages); setReadonly(r.readonly); } })
      .catch((e: Error) => { if (loadedFor.current === conversationId) { if (e instanceof ApiError && e.status === ERASED_STATUS) setErased(true); else setError(e.message); setMessages([]); } })
      .finally(() => { if (loadedFor.current === conversationId) setLoading(false); });
  }, [conversationId]);

  useEffect(() => { setQuestion(resetKey === 0 ? initial.current : ""); input.current?.focus(); }, [resetKey]);

  useEffect(() => {
    const el = input.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [question]);

  const ask = useCallback(async (text: string) => {
    const q = text.trim();
    if (!q || inflight.current) return;
    inflight.current = true; // a ref, so two clicks in the same frame cannot both start an answer
    setError(null);
    setQuestion("");
    setAsking({ question: q, steps: [] });
    const ctl = new AbortController();
    abort.current = ctl;
    let cid = conversationId;
    askingCid.current = cid;
    let started = false;
    try {
      await streamSse<StreamEvent>(`/api/vyx/spaces/${space.id}/chat`, { question: q, conversation_id: conversationId, mode }, (e) => {
        if (e.type === "conversation") { started = true; cid = e.conversation.id; askingCid.current = cid; loadedFor.current = cid; onConversation(cid); return; }
        if (loadedFor.current !== cid) return;
        if (e.type === "step") setAsking((a) => (a ? { ...a, steps: [...a.steps, e.label] } : a));
        if (e.type === "message") setMessages((ms) => [...ms, { ...e.message, question: q }]);
      }, ctl.signal);
    } catch (e) {
      if ((e as Error).name !== "AbortError") {
        setError((e as Error).message);
        if (!started) setQuestion(q); // the server refused it before opening a chat: give the text back
      }
    } finally {
      abort.current = null;
      askingCid.current = null;
      inflight.current = false;
      if (cid && loadedFor.current === cid) {
        try { const r = await api<{ messages: VyxMessage[] }>(`/api/vyx/conversations/${cid}`); if (loadedFor.current === cid) setMessages(r.messages); } catch (e) { setError((e as Error).message); }
      }
      setAsking(null);
      onConversationsChanged();
      input.current?.focus();
    }
  }, [conversationId, mode, onConversation, onConversationsChanged, space.id]);

  /** Stop asks the server to cancel first, so the stopped note is saved before the chat is read again. */
  const stop = useCallback(async () => {
    const cid = askingCid.current;
    if (cid) { try { await api(`/api/vyx/conversations/${cid}/stop`, { method: "POST", quiet: true }); } catch { /* the answer may already be done */ } }
    abort.current?.abort();
  }, []);

  const notReady = !!status.data && !status.data.ready;
  const canAsk = space.access !== "CAN_VIEW" && !readonly;
  const turns: { user: string; reply?: VyxMessage }[] = [];
  let lastUser: string | null = null;
  const locked = messages.some((m) => m.content_locked);
  for (const m of locked ? [] : messages) {
    if (m.role === "user") { if (lastUser !== null) turns.push({ user: lastUser }); lastUser = m.content; }
    else { turns.push({ user: m.question ?? lastUser ?? "", reply: m }); lastUser = null; }
  }
  if (lastUser !== null && !asking) turns.push({ user: lastUser });
  const landing = turns.length === 0 && !asking && !loading && !locked && !erased;
  const lastReply = turns.length > 0 ? turns[turns.length - 1].reply : undefined;
  const replying = lastReply?.kind === "clarification";
  const placeholder = notReady ? "Configure a model to ask questions"
    : space.access === "CAN_VIEW" ? "You can view this space but not ask questions"
    : readonly ? "This chat belongs to someone else, so you can read it but not continue it"
    : replying ? "Answer Vyx's question..." : "Ask your question...";

  const composer = (
    <div className="mx-auto w-full max-w-[920px] shrink-0 px-1">
      {notReady && status.data && <div className="mb-3"><SetupState status={status.data} what="Vyx" /></div>}
      <div className="rounded-2xl border border-[var(--line-strong)] bg-[var(--surface-2)] p-3 shadow-[var(--shadow-card)] transition-[border-color,box-shadow] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring),var(--glow-soft)]">
        <textarea ref={input} value={question} onChange={(e) => setQuestion(e.target.value)} rows={1} aria-label="Ask your question" disabled={notReady || !canAsk} maxLength={4000}
          placeholder={placeholder} autoFocus
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void ask(question); } }}
          className="mb-2 block max-h-[200px] min-h-[36px] w-full resize-none bg-transparent px-1 py-2 outline-none placeholder:text-[var(--faint)] disabled:opacity-60" />
        <div className="flex h-8 items-center gap-2">
          <Badge tone="cyan" icon={<Database />}>{space.engine}, {space.tables.length} table{space.tables.length === 1 ? "" : "s"}</Badge>
          <div role="radiogroup" aria-label="Answer mode" className="flex shrink-0 rounded-full border border-[var(--line-strong)] p-0.5 text-[12px]">
            {([["fast", "Fast", <Zap key="f" size={12} />, "Answers sooner: one attempt, no graph hints, summary or follow-up questions"], ["deep", "Deep", <Brain key="d" size={12} />, "Full answer: graph hints, a retry on errors, a written summary and follow-up questions"]] as const).map(([value, name, icon, hint]) => (
              <button key={value} type="button" role="radio" aria-checked={mode === value} title={hint} disabled={!!asking} onClick={() => setMode(value)}
                className={cx("inline-flex cursor-pointer items-center gap-1 rounded-full px-2.5 py-0.5 font-medium disabled:cursor-not-allowed", mode === value ? "bg-[var(--accent-bg)] text-[var(--accent-text)]" : "text-[var(--muted)] hover:text-[var(--text)]")}>
                {icon}{name}
              </button>
            ))}
          </div>
          <span className="ml-auto hidden text-[12px] text-[var(--faint)] sm:block">Enter to send, Shift+Enter for a new line</span>
          {asking ? (
            <IconButton label="Stop" icon={<Square className="fill-current" />} onClick={() => { void stop(); }} className="size-8 rounded-full bg-[var(--err-bg)] text-[var(--err)] hover:bg-[var(--err-bg)] hover:text-[var(--err)]" />
          ) : (
            <button type="button" aria-label="Send" disabled={!question.trim() || notReady || !canAsk} onClick={() => { void ask(question); }}
              className="ls-primary inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full disabled:cursor-not-allowed">
              <ArrowUp size={16} />
            </button>
          )}
        </div>
      </div>
      <p className="mt-2 text-center text-[12px] leading-4 text-[var(--faint)]">Always review the accuracy of responses.</p>
    </div>
  );

  if (landing) {
    return (
      <div className="flex h-full min-h-0 flex-col justify-center overflow-auto py-6">
        <div className="mx-auto w-full max-w-[920px] px-1">
          <div className="flex flex-col items-center text-center">
            <VyxMark size={56} glow />
            <h2 className="mt-5 text-[28px] font-semibold leading-9 tracking-[-0.02em]">What would you like to know?</h2>
            <p className="mt-2 max-w-[560px] break-words text-[var(--muted)]">{space.description || `Ask questions about ${space.tables.map(([, t]) => t).slice(0, 3).join(", ")}${space.tables.length > 3 ? " and more" : ""}. Vyx shows the SQL it ran.`}</p>
          </div>
          {error && <div className="mt-6"><ErrorBanner>{error}</ErrorBanner></div>}
        </div>
        <div className="mt-8">{composer}</div>
        {space.sample_questions.length > 0 && canAsk && !notReady && (
          <ul className="mx-auto mt-5 grid w-full max-w-[920px] grid-cols-1 gap-2 px-1 md:grid-cols-2">
            {space.sample_questions.map((q) => (
              <li key={q}>
                <button type="button" onClick={() => { void ask(q); }}
                  className="flex h-full w-full cursor-pointer items-center gap-3 rounded-xl border border-[var(--divider)] bg-[var(--surface-1)] px-3.5 py-3 text-left transition-colors hover:border-[var(--accent-2-line)] hover:bg-[var(--accent-2-bg)]">
                  <IconTile icon={<Sparkles />} hue="violet" size="sm" />
                  <span className="line-clamp-2 min-w-0 break-words">{q}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 overflow-auto px-1 pt-2">
        <div className="mx-auto max-w-[920px] space-y-6 pb-6">
          {error && <ErrorBanner>{error}</ErrorBanner>}
          {loading && <div className="flex justify-center py-10"><Spinner size={20} /></div>}
          {(locked || erased) && <LockedContent erased={erased} />}
          {turns.map((t, i) => (
            <div key={t.reply?.id ?? `u${i}`} className="space-y-4">
              <div className="flex justify-end"><div className={BUBBLE}>{t.user}</div></div>
              {t.reply && (
                <div className="flex gap-3">
                  <VyxMark size={24} className="mt-0.5 shrink-0" />
                  <div className="min-w-0 flex-1">
                    <MessageView message={t.reply} space={space} onSpaceChange={onSpaceChange} busy={!!asking} canAsk={canAsk && !notReady} isLast={!asking && i === turns.length - 1}
                      onAsk={(q) => { void ask(q); }}
                      onChange={(nm) => setMessages((ms) => ms.map((x) => (x.id === nm.id ? { ...nm, question: x.question } : x)))} />
                  </div>
                </div>
              )}
            </div>
          ))}
          {asking && (
            <div className="space-y-4">
              <div className="flex justify-end"><div className={BUBBLE}>{asking.question}</div></div>
              <div className="flex gap-3">
                <VyxMark size={24} glow className="mt-0.5 shrink-0" />
                <div role="status" aria-live="polite" className="min-w-0 flex-1 space-y-1 pt-0.5">
                  {asking.steps.length === 0 && <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} className="text-[var(--accent)]" />Starting...</div>}
                  {asking.steps.map((s, i) => {
                    const last = i === asking.steps.length - 1;
                    return (
                      <div key={i} className={cx("flex items-center gap-2", !last && "text-[var(--muted)]")}>
                        {last ? <Spinner size={14} className="text-[var(--accent)]" /> : <Check size={14} className="shrink-0 text-[var(--ok)]" />}{s}
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
          <div ref={bottom} />
        </div>
      </div>
      <div className="pb-1">{composer}</div>
    </div>
  );
}
