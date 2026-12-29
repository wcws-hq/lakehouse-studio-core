// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import dynamic from "next/dynamic";
import { useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { AlertCircle, ChevronDown, Sparkles, Wrench, X } from "lucide-react";
import { Button, IconButton, Menu, Spinner, cx } from "@/components/shell";
import Markdown from "@/components/ai/Markdown";
import { useAiStatus } from "@/components/ai/useAiStatus";
import { MOD } from "@/components/workspace/notebook/lang";
import type { AssistMode } from "./api";
import { SLASH_COMMANDS, setAssistModel, useAssistModel, type CellAssistant, type Stage } from "./useCellAssistant";

const ProposalDiff = dynamic(() => import("./ProposalDiff"), { ssr: false, loading: () => <div className="h-10" /> });

const ANSWER_MODES: AssistMode[] = ["explain", "diagnose"];
const isAnswerMode = (mode: AssistMode | null) => mode !== null && ANSWER_MODES.includes(mode);

/** Where a stage is drawn: the bar under the editor, the card under the output, or nowhere. */
function placement(stage: Stage): "bar" | "card" | null {
  if (stage.kind === "closed") return null;
  if (stage.kind === "prompt" || stage.kind === "proposal") return "bar";
  return isAnswerMode(stage.mode) ? "card" : "bar";
}

const TITLE: Record<AssistMode, string> = {
  sql: "Vyx suggests this code",
  fix: "Vyx suggests this fix",
  optimize: "Vyx suggests this optimization",
  comment: "Vyx suggests these comments",
  explain: "Explanation",
  diagnose: "Diagnosis",
};
const WORKING: Record<AssistMode, string> = {
  sql: "Writing code",
  fix: "Looking for a fix",
  optimize: "Optimizing",
  comment: "Adding comments",
  explain: "Reading the code",
  diagnose: "Diagnosing the error",
};

function ModelMenu() {
  const status = useAiStatus();
  const model = useAssistModel();
  const items = [
    { label: `Auto (routed)${model === null ? " (selected)" : ""}`, onSelect: () => setAssistModel(null) },
    ...(status.data?.models ?? []).map((m) => ({ label: `${m.alias}${m.alias === model ? " (selected)" : ""}`, onSelect: () => setAssistModel(m.alias) })),
  ];
  return (
    <Menu align="end" className="max-h-[280px] overflow-y-auto" items={items} trigger={
      <button type="button" aria-label="Model" title="Model used for this notebook assistant"
        className="inline-flex h-6 max-w-[140px] items-center gap-1 rounded px-1.5 text-[12px] text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]">
        <span className="truncate">{model ?? "Auto"}</span><ChevronDown size={12} />
      </button>} />
  );
}

function ErrorNote({ stage, retry }: { stage: Extract<Stage, { kind: "error" }>; retry: (() => void) | null }) {
  return (
    <div role="alert" className="flex items-start gap-2 px-3 py-2 text-[13px] text-[var(--err)]">
      <AlertCircle size={15} className="mt-0.5 shrink-0" />
      <div className="min-w-0 flex-1 whitespace-pre-wrap break-words">
        {stage.message}
        {stage.setup && <> <Link href="/ai-gateway" className="text-[var(--link)] underline">Open AI Gateway</Link></>}
      </div>
      {retry && <Button size="sm" onClick={retry}>Try again</Button>}
    </div>
  );
}

/** The inline prompt, working state and diff Accept / Reject under a cell's editor. Renders nothing when the assistant is idle or answering below the output. */
export function AssistantBar({ a, running }: { a: CellAssistant; running: boolean }) {
  const { stage } = a;
  const field = useRef<HTMLTextAreaElement>(null);
  const [pick, setPick] = useState(0);
  const where = placement(stage);
  const working = stage.kind === "working";
  const slashQuery = /^\/\w*$/.test(a.input) && (stage.kind === "prompt" || stage.kind === "error") ? a.input.toLowerCase() : null;
  const suggestions = slashQuery === null ? [] : SLASH_COMMANDS.filter((c) => c.command.startsWith(slashQuery) && (!c.sqlOnly || a.language === "sql"));
  const index = Math.min(pick, Math.max(0, suggestions.length - 1));

  useLayoutEffect(() => {
    const el = field.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
  }, [a.input, where]);

  if (where !== "bar" || !a.language) return null;

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return;
    const mod = e.metaKey || e.ctrlKey;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); if (working) a.stop(); else a.close(); return; }
    if (suggestions.length > 0) {
      if (e.key === "ArrowDown") { e.preventDefault(); setPick((index + 1) % suggestions.length); return; }
      if (e.key === "ArrowUp") { e.preventDefault(); setPick((index + suggestions.length - 1) % suggestions.length); return; }
      const chosen = suggestions[index];
      if (e.key === "Tab" || (e.key === "Enter" && !mod && !e.shiftKey && chosen.command !== a.input.trim().toLowerCase())) {
        e.preventDefault();
        a.setInput(`${chosen.command} `);
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (mod && stage.kind === "proposal") { if (!a.stale && !running) a.accept(); return; }
      a.submit();
    }
  };

  return (
    <div data-vyx-assist role="region" aria-label="Vyx assistant" className="mx-2 mb-2 rounded-lg border border-[var(--accent-2-line)] bg-[var(--surface-1)] shadow-[0_0_28px_-14px_var(--accent-2)]">
      <div className="flex items-start gap-2 px-2 py-1.5">
        <Sparkles size={16} className="mt-[7px] shrink-0 text-[var(--accent-2)]" />
        <textarea ref={field} autoFocus rows={1} value={a.input} onChange={(e) => { a.setInput(e.target.value); setPick(0); }} onKeyDown={onKeyDown}
          aria-label="Ask Vyx about this cell" spellCheck={false}
          placeholder={a.language === "sql" ? "Describe the query, or type / for commands" : "Describe the code, or type / for commands"}
          className="min-h-8 min-w-0 flex-1 resize-none bg-transparent py-1.5 text-[13px] leading-5 outline-none placeholder:text-[var(--muted)]" />
        <ModelMenu />
        {working
          ? <Button size="sm" variant="danger" onClick={a.stop}>Stop</Button>
          : <Button size="sm" variant="primary" disabled={!a.input.trim()} onClick={a.submit}>Generate</Button>}
        <IconButton size="sm" label="Close assistant" icon={<X />} onClick={a.close} />
      </div>
      {suggestions.length > 0 && (
        <ul role="listbox" aria-label="Commands" className="mx-2 mb-2 overflow-hidden rounded-md border border-[var(--line)]">
          {suggestions.map((c, i) => (
            <li key={c.command} role="option" aria-selected={i === index}>
              <button type="button" onMouseDown={(e) => e.preventDefault()} onClick={() => { a.setInput(`${c.command} `); field.current?.focus(); }}
                className={cx("flex w-full items-center gap-3 px-2 py-1 text-left text-[13px] hover:bg-[var(--hover)]", i === index && "bg-[var(--selected)]")}>
                <span className="mono w-[90px] shrink-0">{c.command}</span><span className="text-[var(--muted)]">{c.help}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {stage.kind === "working" && (
        <div className="border-t border-[var(--divider)] px-3 py-2" aria-live="polite">
          <div className="flex items-center gap-2 text-[12px] text-[var(--muted)]"><Spinner size={12} />{stage.status ?? WORKING[stage.mode]}{stage.target.scope === "selection" ? " in the selection" : ""} (Esc to stop)</div>
          {stage.text && <pre className="mono mt-2 max-h-[160px] overflow-auto whitespace-pre-wrap break-words text-[12px] leading-5 text-[var(--muted)]">{stage.text}</pre>}
        </div>
      )}
      {stage.kind === "proposal" && a.language && (
        <div className="space-y-2 border-t border-[var(--divider)] px-3 py-2">
          <div className="text-[12px] font-semibold text-[var(--muted)]">{TITLE[stage.mode]}{stage.target.scope === "selection" ? " for the selection" : ""}{stage.reply.model ? ` (${stage.reply.model})` : ""}</div>
          {stage.reply.warning && <div role="alert" className="rounded-md border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-2 py-1 text-[12px] text-[var(--warn)]">{stage.reply.warning}</div>}
          {stage.reply.explanation && <Markdown>{stage.reply.explanation}</Markdown>}
          <ProposalDiff original={stage.target.text} modified={stage.newText} language={a.language} />
          {a.stale && <div role="alert" className="text-[12px] text-[var(--warn)]">The cell changed after this suggestion was made. Regenerate it.</div>}
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="primary" disabled={a.stale || running} onClick={() => a.accept()} title={`Accept (${MOD}+Enter)`}>Accept</Button>
            {stage.mode === "fix" && <Button size="sm" disabled={a.stale || running} onClick={() => a.accept(true)}>Accept and run</Button>}
            <Button size="sm" onClick={a.close} title="Reject (Esc)">Reject</Button>
            {/* A result without a model name was made locally (/prettify), so there is nothing to ask again. */}
            {stage.reply.model && <Button size="sm" variant="ghost" onClick={a.regenerate}>Regenerate</Button>}
            <span className="ml-auto text-[12px] text-[var(--muted)]">Nothing runs until you run the cell. Edit the prompt and press Enter to refine.</span>
          </div>
        </div>
      )}
      {stage.kind === "answer" && (
        <div className="space-y-2 border-t border-[var(--divider)] px-3 py-2">
          {stage.note && <div className="text-[12px] text-[var(--muted)]">{stage.note}</div>}
          {stage.text && <Markdown>{stage.text}</Markdown>}
        </div>
      )}
      {stage.kind === "error" && <div className="border-t border-[var(--divider)]"><ErrorNote stage={stage} retry={stage.mode ? (stage.mode === "sql" ? a.submit : () => a.open(stage.mode!)) : null} /></div>}
    </div>
  );
}

/** Explain and Diagnose answers, drawn below the cell output so they sit next to the error they talk about. */
export function AssistantCard({ a }: { a: CellAssistant }) {
  const { stage } = a;
  if (placement(stage) !== "card" || !a.language) return null;
  const title = stage.kind === "working" || stage.kind === "answer" || stage.kind === "error" ? (stage.mode ? TITLE[stage.mode] : "Vyx") : "Vyx";
  return (
    <div data-vyx-assist role="region" aria-label="Vyx answer" className="mx-2 mb-2 rounded-lg border border-[var(--accent-2-line)] bg-[var(--surface-1)]">
      <div className="flex items-center gap-2 px-3 py-1.5">
        <Sparkles size={14} className="shrink-0 text-[var(--accent-2)]" />
        <span className="text-[12px] font-semibold">{title}</span>
        {stage.kind === "answer" && stage.model && <span className="text-[12px] text-[var(--muted)]">{stage.model}</span>}
        <span className="ml-auto" />
        <IconButton size="sm" label="Dismiss" icon={<X />} onClick={a.close} />
      </div>
      <div className="border-t border-[var(--divider)]">
        {stage.kind === "working" && (
          <div className="px-3 py-2" aria-live="polite">
            <div className="flex items-center gap-2 text-[12px] text-[var(--muted)]"><Spinner size={12} />{stage.status ?? WORKING[stage.mode]} (Esc to stop)<Button size="sm" variant="ghost" onClick={a.stop}>Stop</Button></div>
            {stage.text && <div className="mt-2"><Markdown>{stage.text}</Markdown></div>}
          </div>
        )}
        {stage.kind === "answer" && (
          <div className="space-y-2 px-3 py-2">
            <Markdown>{stage.text}</Markdown>
            {a.hasError && <Button size="sm" variant="primary" icon={<Wrench />} onClick={a.fixFromAnswer}>Fix with Vyx</Button>}
          </div>
        )}
        {stage.kind === "error" && <ErrorNote stage={stage} retry={stage.mode ? () => a.open(stage.mode!) : null} />}
      </div>
    </div>
  );
}
