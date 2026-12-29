// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useImperativeHandle, useMemo, useRef, useState, type KeyboardEvent, type Ref } from "react";
import { ArrowUp, Check, FileCode2, Plus, Square, Table2, X } from "lucide-react";
import { IconButton, Menu, cx } from "@/components/shell";
import { KEY_PROMPTS } from "./api";
import { COMMANDS, activeToken, parseCommand, type Token } from "./logic";
import type { Attachments } from "./types";

const MAX_PICKS = 6;
const MAX_PROMPTS = 50;

/** Prompts sent from this browser, oldest first. The up and down keys walk through them, also after a reload. */
function readPrompts(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY_PROMPTS) ?? "[]") as unknown;
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === "string") : [];
  } catch { return []; }
}

function rememberPrompt(text: string) {
  const all = readPrompts();
  if (all[all.length - 1] === text) return;
  try { localStorage.setItem(KEY_PROMPTS, JSON.stringify([...all, text].slice(-MAX_PROMPTS))); } catch { /* storage unavailable */ }
}

type Pick = { key: string; group: string; label: string; hint: string; insert: string };

export type ComposerHandle = { /** Appends text (a mention) to the message and focuses the box. */ insert(text: string): void };

type Props = {
  tables: { qualified: string; columns: string[] }[];
  queries: { id: string; name: string }[];
  busy: boolean;
  disabled: boolean;
  placeholder: string;
  attached: Attachments;
  onAttached(a: Attachments): void;
  hasResults: boolean;
  /** Receives the text as typed, command included. */
  onSend(text: string): void;
  onStop(): void;
  handle?: Ref<ComposerHandle>;
};

export default function Composer({ tables, queries, busy, disabled, placeholder, attached, onAttached, hasResults, onSend, onStop, handle }: Props) {
  const [text, setText] = useState("");
  const [caret, setCaret] = useState(0);
  const [index, setIndex] = useState(0);
  const [dismissed, setDismissed] = useState<string | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const walk = useRef<{ at: number; draft: string; prompts: string[] } | null>(null);

  useImperativeHandle(handle, () => ({
    insert(t: string) {
      setText((prev) => `${prev}${prev && !/\s$/.test(prev) ? " " : ""}${t} `);
      walk.current = null;
      requestAnimationFrame(() => { const el = box.current; if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); setCaret(el.value.length); } });
    },
  }), []);

  const token: Token | null = useMemo(() => (dismissed === text ? null : activeToken(text, caret)), [text, caret, dismissed]);
  const picks: Pick[] = useMemo(() => {
    if (!token) return [];
    const q = token.query.toLowerCase();
    if (token.kind === "/") {
      return COMMANDS.filter((c) => c.name.toLowerCase().startsWith(q))
        .map((c) => ({ key: c.name, group: "Commands", label: `/${c.name}`, hint: c.usage ? `${c.usage}  ${c.description}` : c.description, insert: `/${c.name} ` }));
    }
    const t = tables.filter((x) => x.qualified.toLowerCase().includes(q)).slice(0, MAX_PICKS)
      .map((x) => ({ key: `t:${x.qualified}`, group: "Tables", label: x.qualified, hint: x.columns.length ? `${x.columns.length} columns` : "Table", insert: `@${x.qualified} ` }));
    const s = queries.filter((x) => !x.name.includes('"') && x.name.toLowerCase().includes(q)).slice(0, MAX_PICKS)
      .map((x) => ({ key: `q:${x.id}`, group: "Queries", label: x.name, hint: "Saved query", insert: `@"${x.name}" ` }));
    return [...t, ...s];
  }, [token, tables, queries]);
  const current = Math.min(index, Math.max(0, picks.length - 1));

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [text]);

  function choose(p: Pick) {
    if (!token) return;
    const next = `${text.slice(0, token.start)}${p.insert}${text.slice(token.end)}`;
    const pos = token.start + p.insert.length;
    setText(next);
    setCaret(pos);
    requestAnimationFrame(() => { box.current?.focus(); box.current?.setSelectionRange(pos, pos); });
  }

  const trimmed = text.trim();
  const parsed = parseCommand(text);
  // A side question may be sent while a run is going; everything else waits for it.
  const sideQuestion = parsed?.command.kind === "side";
  const hasInput = parsed ? (parsed.command.kind === "local" || parsed.rest.length > 0 || parsed.command.fallback.length > 0) : trimmed.length > 0;
  const canSend = !disabled && (!busy || sideQuestion) && hasInput;

  function submit() {
    if (!canSend) return;
    rememberPrompt(trimmed);
    walk.current = null;
    onSend(trimmed);
    setText("");
    setCaret(0);
  }

  function recall(dir: -1 | 1) {
    const w = walk.current ?? { at: -1, draft: text, prompts: readPrompts() };
    if (w.prompts.length === 0) return;
    const start = w.at === -1 ? w.prompts.length : w.at;
    const at = Math.max(0, Math.min(w.prompts.length, start + dir));
    walk.current = { ...w, at };
    setText(at === w.prompts.length ? w.draft : w.prompts[at]);
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.nativeEvent.isComposing) return;
    if (picks.length > 0) {
      if (e.key === "ArrowDown") { e.preventDefault(); setIndex((current + 1) % picks.length); return; }
      if (e.key === "ArrowUp") { e.preventDefault(); setIndex((current - 1 + picks.length) % picks.length); return; }
      if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); choose(picks[current]); return; }
      if (e.key === "Escape") { e.preventDefault(); setDismissed(text); return; }
    }
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); return; }
    const el = e.currentTarget;
    const onFirstLine = !text.slice(0, el.selectionStart).includes("\n");
    const onLastLine = !text.slice(el.selectionEnd).includes("\n");
    if (e.key === "ArrowUp" && onFirstLine && (text === "" || walk.current)) { e.preventDefault(); recall(-1); }
    else if (e.key === "ArrowDown" && onLastLine && walk.current) { e.preventDefault(); recall(1); }
  }

  const chips = [
    attached.query && { key: "query", label: "Current query", icon: <FileCode2 size={12} />, remove: () => onAttached({ ...attached, query: false }) },
    attached.results && { key: "results", label: "Last results", icon: <Table2 size={12} />, remove: () => onAttached({ ...attached, results: false }) },
  ].filter((c) => c !== false);

  return (
    <div className="relative">
      {picks.length > 0 && (
        <div role="listbox" aria-label={token?.kind === "/" ? "Commands" : "Tables and queries"} className="ls-glass ls-pop absolute inset-x-0 bottom-full z-10 mb-1 max-h-64 overflow-auto rounded-lg border border-[var(--line-strong)] py-1 shadow-[var(--shadow-menu)]">
          {picks.map((p, i) => (
            <div key={p.key}>
              {(i === 0 || picks[i - 1].group !== p.group) && token?.kind === "@" && <div className="px-3 pb-0.5 pt-1.5 text-[11px] font-semibold uppercase tracking-wide text-[var(--muted)]">{p.group}</div>}
              <button type="button" role="option" aria-selected={i === current} onMouseDown={(e) => { e.preventDefault(); choose(p); }} onMouseEnter={() => setIndex(i)}
                className={cx("flex w-full items-center gap-3 px-3 py-1.5 text-left", i === current && "bg-[var(--hover)]")}>
                <span className={cx("min-w-0 truncate", token?.kind === "/" && "mono")}>{p.label}</span>
                <span className="ml-auto max-w-[60%] shrink-0 truncate text-[12px] text-[var(--muted)]">{p.hint}</span>
              </button>
            </div>
          ))}
        </div>
      )}
      <div className={cx("rounded-xl border border-[var(--control-border)] bg-[var(--surface-2)] p-2 focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)]", disabled && "opacity-60")}>
        {chips.length > 0 && (
          <div className="mb-1 flex flex-wrap gap-1">
            {chips.map((c) => (
              <span key={c.key} className="inline-flex h-6 items-center gap-1 rounded-md bg-[var(--accent-bg)] pl-2 pr-1 text-[12px] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]">
                {c.icon}{c.label}
                <button type="button" aria-label={`Remove ${c.label}`} onClick={c.remove} className="flex size-4 items-center justify-center rounded hover:bg-[var(--hover)]"><X size={12} /></button>
              </span>
            ))}
          </div>
        )}
        <textarea ref={box} value={text} rows={1} disabled={disabled} aria-label="Message Vyx" placeholder={placeholder} autoFocus maxLength={8000}
          onChange={(e) => { setText(e.target.value); setCaret(e.target.selectionStart); setIndex(0); walk.current = null; }}
          onSelect={(e) => setCaret(e.currentTarget.selectionStart)} onKeyDown={onKeyDown}
          className="block max-h-40 min-h-7 w-full resize-none bg-transparent px-1 py-1 outline-none placeholder:text-[var(--muted)]" />
        <div className="mt-1 flex items-center">
          <Menu disabled={disabled} trigger={<IconButton size="sm" label="Attach context" icon={<Plus />} disabled={disabled} />}
            items={[
              { label: "Attach current query", icon: <FileCode2 />, trailing: attached.query ? <Check size={16} /> : undefined, onSelect: () => onAttached({ ...attached, query: !attached.query }) },
              { label: "Attach last results", icon: <Table2 />, disabled: !hasResults, description: hasResults ? undefined : "Run a query first", trailing: attached.results ? <Check size={16} /> : undefined, onSelect: () => onAttached({ ...attached, results: !attached.results }) },
            ]} />
          <span className="ml-auto" />
          {busy && !(canSend && sideQuestion) ? (
            <IconButton label="Stop" icon={<Square className="fill-current" />} size="sm" onClick={onStop} className="rounded-full" />
          ) : (
            <button type="button" aria-label="Send" disabled={!canSend} onClick={submit}
              className="ls-primary inline-flex size-7 cursor-pointer items-center justify-center rounded-full disabled:cursor-not-allowed">
              <ArrowUp size={14} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
