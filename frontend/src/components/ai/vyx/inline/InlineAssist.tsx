// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ArrowUp, Check, RotateCcw, Square, X } from "lucide-react";
import type { editor as MonacoNs } from "monaco-editor/esm/vs/editor/editor.api";
import { AI_NAME } from "@/lib/brand";
import { Button, Spinner, cx } from "@/components/shell";
import { changedLines, diffLines, type DiffLine } from "@/components/editor/lineDiff";
import { WRITTEN_CLASS, type CodeEditor } from "@/components/sql/MonacoEditor";
import { splitSql } from "@/components/sql/splitSql";
import { VyxIcon } from "../VyxIcon";
import { streamTurn } from "../panel/api";
import { mentionsIn } from "../panel/logic";
import type { TurnFinal, TurnMode } from "../panel/types";

/** A quick action runs as soon as the widget opens, on the selection or the whole query. */
export type InlineStart = { mode: TurnMode; message: string; label: string };

type Range = { startLineNumber: number; startColumn: number; endLineNumber: number; endColumn: number };
/** What a proposal replaces: the selection, the statement the cursor is in, the whole query, or nothing (new SQL goes in at the cursor). */
type Target = { range: Range; text: string; kind: "selection" | "statement" | "whole" | "insert"; prefix: string };

type Props = {
  editor: CodeEditor;
  engine: string;
  schema: string;
  tables(): { qualified: string; columns: string[] }[];
  /** The error of the last failed run, for the Fix action. */
  lastError(): string | null;
  start: InlineStart | null;
  onClose(): void;
};

type Decorations = MonacoNs.IEditorDecorationsCollection;
type Phase = "prompt" | "working" | "proposal" | "error";

const TARGET_CLASS = "ls-vyx-inline-target";
const CONTEXT_LINES = 2;
const ZONE_PADDING = 4;
const NEVER_GROWS_WHEN_TYPING_AT_EDGES = 1; // monaco.editor.TrackedRangeStickiness
let styled = false;
function injectStyle() {
  if (styled) return;
  styled = true;
  const el = document.createElement("style");
  el.textContent = `.${TARGET_CLASS}{background:color-mix(in srgb,var(--err) 10%,transparent)}`;
  document.head.appendChild(el);
}

function targetOf(editor: CodeEditor, wholeByDefault: boolean): Target {
  const model = editor.getModel()!;
  const sel = editor.getSelection();
  if (sel && !sel.isEmpty()) return { range: sel, text: model.getValueInRange(sel), kind: "selection", prefix: "" };
  const pos = editor.getPosition()!;
  const offset = model.getOffsetAt(pos);
  const value = model.getValue();
  if (wholeByDefault && value.trim()) return { range: model.getFullModelRange(), text: value, kind: "whole", prefix: "" };
  const at = splitSql(value).find((s) => offset >= s.start && offset <= s.end);
  if (at) {
    const a = model.getPositionAt(at.start), b = model.getPositionAt(at.end);
    return { range: { startLineNumber: a.lineNumber, startColumn: a.column, endLineNumber: b.lineNumber, endColumn: b.column }, text: at.text, kind: "statement", prefix: "" };
  }
  // New SQL goes onto its own lines after whatever the cursor line holds.
  if (model.getLineContent(pos.lineNumber).trim()) {
    const col = model.getLineMaxColumn(pos.lineNumber);
    return { range: { startLineNumber: pos.lineNumber, startColumn: col, endLineNumber: pos.lineNumber, endColumn: col }, text: "", kind: "insert", prefix: "\n\n" };
  }
  return { range: { startLineNumber: pos.lineNumber, startColumn: pos.column, endLineNumber: pos.lineNumber, endColumn: pos.column }, text: "", kind: "insert", prefix: "" };
}

/** Changed lines with a few unchanged lines around them; longer unchanged stretches collapse into one marker. */
function collapse(lines: DiffLine[]): (DiffLine | { kind: "gap"; hidden: number })[] {
  const keep = lines.map((l, i) => l.kind !== "same" || lines.slice(Math.max(0, i - CONTEXT_LINES), i + CONTEXT_LINES + 1).some((x) => x.kind !== "same"));
  const out: (DiffLine | { kind: "gap"; hidden: number })[] = [];
  let hidden = 0;
  lines.forEach((l, i) => {
    if (keep[i]) {
      if (hidden) { out.push({ kind: "gap", hidden }); hidden = 0; }
      out.push(l);
    } else hidden += 1;
  });
  if (hidden) out.push({ kind: "gap", hidden });
  return out;
}

const TARGET_LABEL: Record<Target["kind"], string> = {
  selection: "Editing the selected SQL",
  statement: "Editing the statement at the cursor",
  whole: "Editing the whole query",
  insert: "New SQL goes in at the cursor",
};

function DiffView({ original, next }: { original: string; next: string }) {
  // Nothing to compare against when the SQL is new: no removed empty line.
  const rows = useMemo(() => collapse(original === "" ? next.split("\n").map((text): DiffLine => ({ kind: "add", text })) : diffLines(original, next)), [original, next]);
  return (
    <pre className="mono max-h-[260px] overflow-auto rounded border border-[var(--divider)] bg-[var(--bg)] py-1 text-[12px] leading-5" aria-label="Proposed change">
      {rows.map((r, i) => r.kind === "gap"
        ? <div key={i} className="px-2 text-[var(--muted)]">{`... ${r.hidden} unchanged line${r.hidden === 1 ? "" : "s"}`}</div>
        : (
          <div key={i} className={cx("flex whitespace-pre-wrap px-2", r.kind === "add" && "bg-[color-mix(in_srgb,var(--ok)_18%,transparent)]", r.kind === "del" && "bg-[color-mix(in_srgb,var(--err)_16%,transparent)]")}>
            <span aria-hidden className="w-4 shrink-0 select-none text-[var(--muted)]">{r.kind === "add" ? "+" : r.kind === "del" ? "-" : " "}</span>
            <span className="min-w-0 break-all">{r.text || " "}</span>
          </div>
        ))}
    </pre>
  );
}

/**
 * Cmd+I in the SQL editor: a prompt under the cursor, then the proposal as an inline diff. Accept writes it into the editor,
 * Reject leaves everything as it was. Nothing runs until the user runs it.
 */
export default function InlineAssist({ editor, engine, schema, tables, lastError, start, onClose }: Props) {
  const [target] = useState(() => { injectStyle(); return targetOf(editor, start !== null); });
  const [dom] = useState(() => {
    const el = document.createElement("div");
    el.style.boxSizing = "border-box";
    el.style.padding = `${ZONE_PADDING}px 12px`;
    return el;
  });
  const [phase, setPhase] = useState<Phase>(start ? "working" : "prompt");
  const [text, setText] = useState("");
  const [stream, setStream] = useState("");
  const [status, setStatus] = useState<string | null>(null);
  const [final, setFinal] = useState<TurnFinal | null>(null);
  const [error, setError] = useState<{ message: string; setup: boolean } | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const abort = useRef<AbortController | null>(null);
  const tracked = useRef<Decorations | null>(null);
  const lastPrompt = useRef<{ mode: TurnMode; message: string; reply: string } | null>(null);
  const key = useRef<(e: KeyboardEvent) => void>(() => undefined);
  const latest = useRef({ phase, text, final });

  useEffect(() => { latest.current = { phase, text, final }; });

  // The proposal is anchored in the editor: a view zone under the target, and a tracked range that follows edits made elsewhere.
  useEffect(() => {
    let zoneId = "";
    const zone = { afterLineNumber: target.range.endLineNumber, heightInPx: 96, domNode: dom, suppressMouseDown: true };
    editor.changeViewZones((a) => { zoneId = a.addZone(zone); });
    tracked.current = editor.createDecorationsCollection([{
      range: target.range,
      options: { className: target.kind === "insert" ? undefined : TARGET_CLASS, isWholeLine: target.kind !== "insert", stickiness: NEVER_GROWS_WHEN_TYPING_AT_EDGES },
    }]);
    const measure = new ResizeObserver(() => {
      const h = (root.current?.offsetHeight ?? 0) + ZONE_PADDING * 2;
      if (h > 0 && h !== zone.heightInPx) {
        zone.heightInPx = h;
        editor.changeViewZones((a) => a.layoutZone(zoneId));
      }
    });
    if (root.current) measure.observe(root.current);
    editor.revealLineInCenterIfOutsideViewport(target.range.endLineNumber);
    return () => {
      measure.disconnect();
      abort.current?.abort();
      if (editor.getModel()) editor.changeViewZones((a) => a.removeZone(zoneId)); // the editor may already be disposed when its tab closes
      tracked.current?.clear();
      tracked.current = null;
      if (editor.getModel()) editor.focus();
    };
  }, [editor, dom, target]);

  // Keys typed in the widget must not reach the editor's own shortcuts (Cmd+Enter runs the query), so they are handled on the zone itself.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { e.stopPropagation(); key.current(e); };
    const swallow = (e: Event) => e.stopPropagation();
    dom.addEventListener("keydown", onKey);
    dom.addEventListener("contextmenu", swallow);
    return () => { dom.removeEventListener("keydown", onKey); dom.removeEventListener("contextmenu", swallow); };
  }, [dom]);

  useEffect(() => {
    if (phase === "prompt") box.current?.focus();
    else root.current?.focus();
  }, [phase]);

  /** Starts a request from the prompt: resets the widget, then asks. */
  function generate(message: string, mode: TurnMode, again: boolean) {
    setPhase("working");
    setStream("");
    setStatus(null);
    setError(null);
    setFinal(null);
    void run(message, mode, again);
  }

  async function run(message: string, mode: TurnMode, again: boolean) {
    abort.current?.abort();
    const ctl = new AbortController();
    abort.current = ctl;
    const fix = mode === "fix";
    const error = fix ? lastError() : null;
    const history = again && lastPrompt.current
      ? [{ role: "user" as const, content: lastPrompt.current.message }, { role: "assistant" as const, content: lastPrompt.current.reply }] : [];
    lastPrompt.current = { mode, message, reply: lastPrompt.current?.reply ?? "" };
    let acc = "";
    let done: TurnFinal | null = null;
    let failed: { message: string; setup: boolean } | null = null;
    try {
      await streamTurn({
        mode, message: again ? "Write a different version that still does what I asked." : message, engine, schema_name: schema || null, current_sql: target.text,
        last_result: error ? { columns: [], rows: [], row_count: 0, truncated: false, error } : null, history, attempts: error ? [{ sql: target.text, error }] : [],
        mentions: mentionsIn(message, tables()), references: [], model: null,
      }, (e) => {
        if (e.type === "token") { acc += e.text; setStream(acc); }
        else if (e.type === "status") { acc = ""; setStream(""); setStatus(e.message); }
        else if (e.type === "final") done = e;
        else failed = { message: e.message, setup: e.setup };
      }, ctl.signal);
    } catch (e) {
      if (ctl.signal.aborted) return;
      failed = { message: e instanceof Error ? e.message : String(e), setup: false };
    }
    if (ctl.signal.aborted) return;
    const f = done as TurnFinal | null;
    const err = failed as { message: string; setup: boolean } | null;
    if (err || !f) { setError(err ?? { message: "The model stopped without an answer. Try again.", setup: false }); setPhase("error"); return; }
    lastPrompt.current = { mode, message, reply: f.text };
    if (!f.sql) { setError({ message: f.reason ?? (f.explanation || "The model did not return SQL."), setup: false }); setFinal(f); setPhase("error"); return; }
    setFinal(f);
    setPhase("proposal");
  }

  // A quick action starts on open. Strict mode mounts twice: the first run is aborted by the cleanup above and the second one is the real one.
  useEffect(() => {
    if (start) void run(start.message, start.mode, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const sql = final?.sql ?? "";
  const blocked = final ? final.refused || !final.valid : true;
  const blockedReason = final?.refused ? final.refusal : final?.validation_error;

  function accept() {
    const model = editor.getModel();
    const range = tracked.current?.getRange(0);
    if (!model || !range || !sql || blocked) return;
    if (model.getValueInRange(range) !== target.text) {
      setError({ message: "The text changed while the suggestion was open. Generate it again.", setup: false });
      setPhase("error");
      return;
    }
    const inserted = target.prefix + sql;
    const startOffset = model.getOffsetAt({ lineNumber: range.startLineNumber, column: range.startColumn });
    editor.pushUndoStop();
    model.pushEditOperations(editor.getSelections(), [{ range, text: inserted }], () => null);
    editor.pushUndoStop();
    const firstLine = model.getPositionAt(startOffset + target.prefix.length).lineNumber;
    const marks = editor.createDecorationsCollection(changedLines(target.text, sql).map((n) => ({
      range: { startLineNumber: firstLine + n - 1, startColumn: 1, endLineNumber: firstLine + n - 1, endColumn: 1 }, options: { isWholeLine: true, className: WRITTEN_CLASS },
    })));
    const sub = editor.onDidChangeModelContent(() => { marks.clear(); sub.dispose(); });
    onClose();
  }

  function submit() {
    const message = latest.current.text.trim();
    if (message) generate(message, "sql", false);
  }

  useEffect(() => {
    key.current = (e) => {
      if (e.isComposing) return;
      const { phase: p } = latest.current;
      const mod = e.metaKey || e.ctrlKey;
      if (e.key === "Escape") { e.preventDefault(); if (p === "working" && !start) { abort.current?.abort(); setPhase("prompt"); } else onClose(); return; }
      if (e.key === "Enter" && !e.shiftKey && p === "prompt") { e.preventDefault(); submit(); return; }
      // Enter on a focused button presses that button; only the widget itself (or Cmd+Enter anywhere in it) accepts.
      if (e.key === "Enter" && !e.shiftKey && p === "proposal" && (mod || e.target === root.current)) { e.preventDefault(); accept(); }
    };
  });

  const header = start?.label ?? (phase === "prompt" ? `Ask ${AI_NAME}` : AI_NAME);

  return createPortal(
    <div ref={root} tabIndex={-1} role="group" aria-label={`${AI_NAME} inline assistant`} className="rounded-xl border border-[var(--accent-2-line)] bg-[var(--surface-2)] p-2.5 shadow-[var(--shadow-card)] outline-none">
      <div className="mb-1.5 flex items-center gap-2 text-[12px] text-[var(--muted)]">
        <VyxIcon size={14} className="text-[var(--accent-2)]" aria-hidden />
        <span className="font-semibold text-[var(--text)]">{header}</span>
        <span className="min-w-0 flex-1 truncate">{TARGET_LABEL[target.kind]}</span>
        <button type="button" aria-label="Close" onClick={onClose} className="flex size-5 items-center justify-center rounded hover:bg-[var(--hover)]"><X size={14} /></button>
      </div>

      {phase === "prompt" && (
        <>
          <div className="flex items-end gap-2">
            <textarea ref={box} value={text} rows={1} maxLength={8000} aria-label={`Describe what ${AI_NAME} should write`}
              placeholder={target.kind === "insert" ? "Describe the query to write. @schema.table mentions a table" : "Describe the change. @schema.table mentions a table"}
              onChange={(e) => { setText(e.target.value); e.currentTarget.style.height = "auto"; e.currentTarget.style.height = `${Math.min(e.currentTarget.scrollHeight, 110)}px`; }}
              className="block max-h-28 min-h-7 flex-1 resize-none rounded border border-[var(--control-border)] bg-[var(--surface-1)] px-2 py-1 outline-none focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]" />
            <button type="button" aria-label="Generate" disabled={!text.trim()} onClick={submit}
              className="ls-primary inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-full disabled:cursor-not-allowed">
              <ArrowUp size={14} />
            </button>
          </div>
          <div className="mt-1 text-[11px] text-[var(--muted)]">Enter to generate, Esc to close. Nothing runs until you run it.</div>
        </>
      )}

      {phase === "working" && (
        <div role="status">
          <div className="flex items-center gap-2 text-[var(--muted)]">
            <Spinner size={14} />{status ?? "Writing"}...
            <button type="button" onClick={() => { abort.current?.abort(); if (start) onClose(); else setPhase("prompt"); }} className="ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 hover:bg-[var(--hover)]"><Square size={12} className="fill-current" />Stop</button>
          </div>
          {stream && <pre className="mono mt-1.5 max-h-[120px] overflow-hidden whitespace-pre-wrap break-words rounded bg-[var(--bg)] p-2 text-[12px] leading-5 text-[var(--muted)]">{stream.split("\n").slice(-6).join("\n")}</pre>}
        </div>
      )}

      {phase === "proposal" && final && (
        <>
          {final.explanation && <p className="mb-1.5 text-[var(--muted)]">{final.explanation}</p>}
          <DiffView original={target.text} next={sql} />
          {blocked && <p role="alert" className="mt-1.5 text-[var(--err)]">{blockedReason ?? "The SQL did not pass validation."}</p>}
          {!blocked && final.kind === "write" && <p className="mt-1.5 text-[var(--warn)]">This statement changes data. It only runs when you run it.</p>}
          {final.reason && !blocked && <p className="mt-1.5 text-[12px] text-[var(--muted)]">{final.reason}</p>}
          <div className="mt-2 flex items-center gap-2">
            <Button size="sm" variant="primary" icon={<Check />} disabled={blocked} onClick={accept}>Accept</Button>
            <Button size="sm" onClick={onClose}>Reject</Button>
            <Button size="sm" variant="ghost" icon={<RotateCcw />} onClick={() => { const p = lastPrompt.current; if (p) generate(p.message, p.mode, true); }}>Regenerate</Button>
            <span className="ml-auto text-[11px] text-[var(--muted)]">Enter accepts, Esc rejects</span>
          </div>
        </>
      )}

      {phase === "error" && error && (
        <>
          <p role="alert" className="text-[var(--err)]">{error.message}</p>
          {final?.text && !final.sql && <p className="mt-1 whitespace-pre-wrap text-[var(--muted)]">{final.explanation || final.text}</p>}
          <div className="mt-2 flex items-center gap-2">
            {error.setup && <Button size="sm" variant="primary" href="/ai-gateway">Open AI Gateway</Button>}
            {!error.setup && <Button size="sm" icon={<RotateCcw />} onClick={() => { const p = lastPrompt.current; if (p) generate(p.message, p.mode, false); }}>Try again</Button>}
            <Button size="sm" variant="ghost" onClick={onClose}>Close</Button>
          </div>
        </>
      )}
    </div>,
    dom,
  );
}
