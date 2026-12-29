// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { AlertTriangle, Check, ChevronDown, ChevronRight, FilePen, OctagonX, Search, ShieldAlert, ShieldCheck, Table2, Wrench, XCircle } from "lucide-react";
import { Badge, Button, IconTile, Spinner, cx, type Hue } from "@/components/shell";
import { AI_NAME } from "@/lib/brand";
import AnswerMarkdown, { type CodeActions } from "./AnswerMarkdown";
import type { Decision, PanelMessage } from "./types";

type Of<T extends PanelMessage["type"]> = Extract<PanelMessage, { type: T }>;

const HUE: Record<"neutral" | "ok" | "warn" | "err", Hue> = { neutral: "blue", ok: "emerald", warn: "amber", err: "rose" };
type Tone = keyof typeof HUE;

function SqlText({ sql }: { sql: string }) {
  return <pre className="mono max-h-[220px] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-2 text-[12px] leading-5">{sql}</pre>;
}

/** A card whose body opens and closes. The header always says what happened. */
function Step({ icon, title, subtitle, tone = "neutral", defaultOpen = false, children }:
  { icon: ReactNode; title: ReactNode; subtitle?: ReactNode; tone?: Tone; defaultOpen?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-2)]">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left hover:bg-[var(--hover)]">
        <IconTile icon={icon} hue={HUE[tone]} size="sm" />
        <span className="min-w-0 flex-1">
          <span className="block font-semibold">{title}</span>
          {subtitle && <span className="block truncate text-[12px] text-[var(--muted)]">{subtitle}</span>}
        </span>
        {open ? <ChevronDown size={16} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={16} className="shrink-0 text-[var(--muted)]" />}
      </button>
      {open && <div className="space-y-2 border-t border-[var(--divider)] p-3">{children}</div>}
    </div>
  );
}

const firstLine = (s: string) => s.split("\n").find((l) => l.trim()) ?? s;

const DECISION: Record<Decision, string> = {
  pending: "Waiting for your answer",
  allow_once: "You allowed this once",
  allow_chat: "You allowed queries for this chat",
  allow_readonly: "You always allow read-only queries",
  auto_chat: "Ran without asking, as allowed for this chat",
  auto_readonly: "Ran without asking, as read-only queries are always allowed",
  auto_turn: "Ran without asking, as you allowed this request",
  declined: "You chose to run it yourself",
  refused: "Refused by the environment",
  cancelled: "Stopped before an answer",
  expired: "No answer was given before the chat closed",
};

function PermissionCard({ m, onDecide }: { m: Of<"permission_request">; onDecide(id: string, d: Decision): void }) {
  const auto = m.decision === "auto_chat" || m.decision === "auto_readonly" || m.decision === "auto_turn";
  if (auto) return <div className="flex items-center gap-2 px-1 text-[12px] text-[var(--muted)]"><ShieldCheck size={14} />{DECISION[m.decision]}</div>;
  const write = m.kind === "write";
  const refused = m.decision === "refused";
  const pending = m.decision === "pending";
  return (
    <div className={cx("rounded-xl border p-3", refused ? "border-[var(--accent-6-line)] bg-[var(--err-bg)]" : write ? "border-[var(--accent-5-line)] bg-[var(--warn-bg)]" : "border-[var(--line)] bg-[var(--surface-2)]")}>
      <div className="flex items-center gap-2 font-semibold">
        {write || refused ? <ShieldAlert size={16} className={refused ? "text-[var(--err)]" : "text-[var(--warn)]"} /> : <ShieldCheck size={16} className="text-[var(--accent-text)]" />}
        {refused ? "This statement was refused" : write ? `${AI_NAME} wants to run a statement that changes data` : `${AI_NAME} wants to run this query`}
      </div>
      <div className="mt-2 space-y-2">
        {m.statements.map((s, i) => (
          <div key={i}>
            <div className="mb-1 flex items-center gap-2 text-[12px]">
              <Badge tone={s.write ? "warn" : "neutral"}>{s.kind}</Badge>
              <span className="text-[var(--muted)]">{s.write ? "Changes data or objects" : "Read only"}</span>
            </div>
            <SqlText sql={s.text} />
          </div>
        ))}
        {m.statements.length === 0 && <SqlText sql={m.sql} />}
      </div>
      {m.note && <p className={cx("mt-2 text-[12px]", refused ? "text-[var(--err)]" : "text-[var(--warn)]")}>{m.note}</p>}
      {pending ? (
        <div className="mt-3 flex flex-wrap gap-2">
          <Button size="sm" variant="primary" onClick={() => onDecide(m.id, "allow_once")}>{write && m.statements.length > 1 ? `Allow ${m.statements.length} statements once` : "Allow once"}</Button>
          {!write && <Button size="sm" onClick={() => onDecide(m.id, "allow_chat")}>Allow all for this chat</Button>}
          {!write && <Button size="sm" onClick={() => onDecide(m.id, "allow_readonly")}>Always allow read-only</Button>}
          <Button size="sm" variant="ghost" onClick={() => onDecide(m.id, "declined")}>No, I&apos;ll run it myself</Button>
        </div>
      ) : (
        <p className="mt-2 text-[12px] text-[var(--muted)]">{DECISION[m.decision]}</p>
      )}
    </div>
  );
}

export type FindActions = {
  /** Adds `@mention` text to the composer. */
  mention(text: string): void;
  insert(text: string): void;
  openQuery(id: string): void;
};

function SearchCard({ m, find }: { m: Of<"search_results">; find: FindActions }) {
  const tables = m.kind === "tables";
  return (
    <div className="rounded-lg border border-[var(--divider)]">
      <div className="flex items-center gap-2 border-b border-[var(--divider)] px-3 py-2 font-semibold">
        <Search size={16} className="text-[var(--muted)]" />
        {m.items.length === 0 ? `No ${noun(m.kind, 0)} match "${m.term}"` : `${m.items.length} ${noun(m.kind, m.items.length)} for "${m.term}"`}
      </div>
      <ul className="max-h-[260px] overflow-auto py-1">
        {m.items.map((it) => (
          <li key={it.id ?? it.label} className="flex items-center gap-1 px-1">
            <button type="button" onClick={() => (it.id ? find.openQuery(it.id) : find.mention(`@${it.label}`))}
              title={it.id ? "Open this query in a tab" : "Add as an @mention to your message"}
              className="flex min-w-0 flex-1 flex-col rounded px-2 py-1 text-left hover:bg-[var(--hover)]">
              <span className={cx("truncate", tables && "mono")}>{it.label}</span>
              <span className="truncate text-[12px] text-[var(--muted)]">{it.hint}</span>
            </button>
            {tables
              ? <Button size="sm" variant="ghost" onClick={() => find.insert(it.label)}>Insert</Button>
              : <Button size="sm" variant="ghost" onClick={() => find.mention(`@"${it.label}"`)}>@mention</Button>}
          </li>
        ))}
      </ul>
    </div>
  );
}

const noun = (kind: "tables" | "queries", n: number) => (kind === "tables" ? (n === 1 ? "table" : "tables") : (n === 1 ? "saved query" : "saved queries"));

type Props = {
  message: PanelMessage;
  /** The newest editor write that was not undone: the only one that offers Undo. */
  undoable: boolean;
  busy: boolean;
  actions: CodeActions;
  find: FindActions;
  onDecide(id: string, d: Decision): void;
  onUndo(id: string): void;
};

/** One entry of the transcript: text bubbles and the cards of the agent loop. */
export default function MessageItem({ message: m, undoable, busy, actions, find, onDecide, onUndo }: Props) {
  switch (m.type) {
    case "user":
      return (
        <div className="ml-auto w-fit max-w-[92%]">
          <div className="whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-[var(--accent-bg)] px-3 py-2 shadow-[inset_0_0_0_1px_var(--accent-line)]">{m.text}</div>
          {(m.attached.length > 0 || m.mentions.length > 0) && (
            <div className="mt-1 flex flex-wrap justify-end gap-1 text-[12px] text-[var(--muted)]">
              {m.attached.includes("query") && <span className="rounded bg-[var(--nav-active)] px-1.5">Current query</span>}
              {m.attached.includes("results") && <span className="rounded bg-[var(--nav-active)] px-1.5">Last results</span>}
              {m.mentions.map((t) => <span key={t} className="mono rounded bg-[var(--nav-active)] px-1.5">{t}</span>)}
            </div>
          )}
        </div>
      );
    case "assistant":
      return (
        <div>
          {m.side && <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-[var(--muted)]">Side question</div>}
          <AnswerMarkdown actions={actions}>{m.text}</AnswerMarkdown>
          {m.model && <div className="mt-1 text-[11px] text-[var(--muted)]">{m.model}{m.tables.length ? `, tables: ${m.tables.join(", ")}` : ""}</div>}
        </div>
      );
    case "error":
      return <div role="alert" className="flex gap-2 rounded-xl border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]"><XCircle size={16} className="mt-0.5 shrink-0" /><span className="min-w-0 break-words">{m.text}</span></div>;
    case "editor_write":
      return (
        <div className="flex items-center gap-2 px-1 text-[12px] text-[var(--muted)]">
          <FilePen size={14} />
          <span className="flex-1">{m.undone ? "Editor restored to the previous SQL" : "Wrote the SQL into the editor"}</span>
          {undoable && !m.undone && <Button size="sm" variant="ghost" disabled={busy} onClick={() => onUndo(m.id)}>Undo</Button>}
        </div>
      );
    case "permission_request":
      return <PermissionCard m={m} onDecide={onDecide} />;
    case "run_result":
      return (
        <div className="flex items-start gap-2.5 rounded-xl border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2.5">
          <IconTile icon={<Table2 />} hue="emerald" size="sm" />
          <div className="min-w-0">
            <div className="font-semibold">Query ran</div>
            <div className="text-[var(--muted)]">{m.text}</div>
          </div>
        </div>
      );
    case "run_error":
      return (
        <Step icon={<AlertTriangle />} tone="err" title="The query failed" subtitle={firstLine(m.error)}>
          <SqlText sql={m.sql} />
          <pre className="mono max-h-[200px] overflow-auto whitespace-pre-wrap break-words text-[12px] leading-5 text-[var(--err)]">{m.error}</pre>
        </Step>
      );
    case "fix_attempt":
      return (
        <Step icon={<Wrench />} title={`Fix attempt ${m.attempt} of ${m.max}`} subtitle={m.reason ?? firstLine(m.explanation || m.error)}>
          <div className="text-[12px] text-[var(--muted)]">Problem being fixed</div>
          <pre className="mono max-h-[120px] overflow-auto whitespace-pre-wrap break-words text-[12px] leading-5">{m.error}</pre>
          {(m.reason || m.explanation) && <p>{m.reason ?? m.explanation}</p>}
          <div className="text-[12px] text-[var(--muted)]">New SQL</div>
          <SqlText sql={m.sql} />
        </Step>
      );
    case "done":
      return <div className="flex items-center gap-1.5 px-1 text-[12px] text-[var(--ok)]"><Check size={14} />{m.text}</div>;
    case "stopped":
      return (
        <div className={cx("flex items-start gap-2 rounded-xl border px-3 py-2", m.reason === "user" ? "border-[var(--line)] bg-[var(--surface-2)] text-[var(--muted)]" : "border-[var(--accent-5-line)] bg-[var(--warn-bg)]")}>
          <OctagonX size={16} className={cx("mt-0.5 shrink-0", m.reason === "user" ? "text-[var(--muted)]" : "text-[var(--warn)]")} />
          <span className="min-w-0 break-words">{m.text}</span>
        </div>
      );
    case "search_results":
      return <SearchCard m={m} find={find} />;
  }
}

/** The line under the transcript while the agent works. */
export function Working({ phase }: { phase: string }) {
  return <div className="flex items-center gap-2 px-1 text-[var(--muted)]" role="status"><Spinner size={14} />{phase}...</div>;
}
