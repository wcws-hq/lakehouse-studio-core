// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { NotebookCell } from "@/components/workspace/types";
import type { CellEditorHandle } from "@/components/workspace/notebook/CellEditor";
import { formatSql } from "@/components/workspace/notebook/formatSql";
import { resolveCell } from "@/components/workspace/notebook/lang";
import { KEY_MODEL, streamCellTurn, type AssistMode, type CellLang, type CellTurnBody, type CellTurnFinal, type ContextCell } from "./api";

const MAX_CODE_CHARS = 50_000;
const MAX_ERROR_CHARS = 7_000;

/** Slash commands of the inline prompt. `mode` null means the command runs locally. */
export const SLASH_COMMANDS: { command: string; mode: AssistMode | null; help: string; sqlOnly?: boolean }[] = [
  { command: "/fix", mode: "fix", help: "Propose a fix for the error of this cell" },
  { command: "/explain", mode: "explain", help: "Explain what this code does" },
  { command: "/optimize", mode: "optimize", help: "Suggest performance improvements" },
  { command: "/doc", mode: "comment", help: "Add comments and docstrings" },
  { command: "/prettify", mode: null, help: "Format this SQL for readability", sqlOnly: true },
];

/** The part of the editor text the assistant works on, as offsets into `base` (the full editor text when the request was made). */
type Target = { base: string; start: number; end: number; prefix: string; text: string; scope: "cell" | "selection" };

type Reply = { code: string; explanation: string; model: string; warning: string | null };

export type Stage =
  | { kind: "closed" }
  | { kind: "prompt" }
  | { kind: "working"; mode: AssistMode; text: string; status: string | null; target: Target }
  | { kind: "proposal"; mode: AssistMode; message: string; target: Target; reply: Reply; newText: string }
  | { kind: "answer"; mode: AssistMode; message: string; target: Target; text: string; model: string; note: string | null }
  | { kind: "error"; message: string; setup: boolean; mode: AssistMode | null };

export type CellAssistant = {
  stage: Stage;
  /** null for markdown cells, which have no assistant. */
  language: CellLang | null;
  input: string;
  setInput: (value: string) => void;
  /** The cell code changed after the proposal was made. */
  stale: boolean;
  hasError: boolean;
  /** Opens the prompt (mode "sql") or runs the quick action right away. */
  open: (mode?: AssistMode) => void;
  submit: () => void;
  regenerate: () => void;
  stop: () => void;
  accept: (andRun?: boolean) => void;
  close: () => void;
  /** Runs "fix" for the cell, using the last answer as context. */
  fixFromAnswer: () => void;
};

// The chosen model is shared by every cell of every notebook and remembered by the browser.
let chosenModel: string | null = typeof localStorage === "undefined" ? null : localStorage.getItem(KEY_MODEL);
const modelListeners = new Set<() => void>();
export function setAssistModel(alias: string | null) {
  chosenModel = alias;
  try { if (alias) localStorage.setItem(KEY_MODEL, alias); else localStorage.removeItem(KEY_MODEL); } catch { /* the choice lasts for this tab only */ }
  modelListeners.forEach((l) => l());
}
export function useAssistModel(): string | null {
  return useSyncExternalStore((cb) => { modelListeners.add(cb); return () => { modelListeners.delete(cb); }; }, () => chosenModel, () => null);
}

/** Cells other parts of the editor (menus, shortcuts) can drive, keyed by cell id. */
const handles = new Map<string, (mode?: AssistMode) => void>();
export function assistCell(cellId: string, mode?: AssistMode): boolean {
  const open = handles.get(cellId);
  open?.(mode);
  return open !== undefined;
}

function capture(editor: CellEditorHandle | null, cell: NotebookCell): Target {
  const model = editor?.getModel() ?? null;
  const base = model ? model.getValue() : cell.source;
  let start = 0;
  let prefix = "";
  if (resolveCell({ ...cell, source: base }).magic) {
    const nl = base.indexOf("\n");
    start = nl < 0 ? base.length : nl + 1;
    if (nl < 0) prefix = "\n";
  }
  let end = base.length;
  let scope: Target["scope"] = "cell";
  const sel = editor?.getSelection();
  if (editor && model && sel && !sel.isEmpty()) {
    const a = model.getOffsetAt(sel.getStartPosition());
    const b = model.getOffsetAt(sel.getEndPosition());
    if (b > start) { start = Math.max(a, start); end = b; prefix = ""; scope = "selection"; }
  }
  return { base, start, end, prefix, text: base.slice(start, end), scope };
}

/** Drops a leading %sql / %python line and trailing blank lines from model code; keeps the original's final newline habit. */
function tidy(code: string, original: string): string {
  const lines = code.replace(/\r\n/g, "\n").split("\n");
  if (/^\s*%(sql|python)\s*$/i.test(lines[0] ?? "")) lines.shift();
  const body = lines.join("\n").replace(/\s+$/, "");
  return original.endsWith("\n") && body ? `${body}\n` : body;
}

function sameCode(a: string, b: string): boolean {
  return a.replace(/\s+/g, " ").trim() === b.replace(/\s+/g, " ").trim();
}

function failedOutput(cell: NotebookCell): string | null {
  const e = cell.output?.error;
  if (!e) return null;
  const full = (e.traceback || `${e.ename}: ${e.evalue}`).trim();
  return full.length > MAX_ERROR_CHARS ? `... ${full.slice(-MAX_ERROR_CHARS)}` : full;
}

export function useCellAssistant(p: {
  cell: NotebookCell;
  index: number;
  engine: string;
  getEditor: () => CellEditorHandle | null;
  getContext: () => ContextCell[];
  change: (source: string) => void;
  run: () => void;
}): CellAssistant {
  const [stage, setStageState] = useState<Stage>({ kind: "closed" });
  const [input, setInput] = useState("");
  const model = useAssistModel();
  const { language: resolved } = resolveCell(p.cell);
  const language: CellLang | null = resolved === "markdown" ? null : resolved;
  const latest = useRef({ ...p, language, model, input });
  const stageRef = useRef(stage);
  const abort = useRef<AbortController | null>(null);
  const frame = useRef(0);
  const pendingText = useRef("");

  useEffect(() => { latest.current = { ...p, language, model, input }; });
  const setStage = useCallback((s: Stage) => { stageRef.current = s; setStageState(s); }, []);

  const finishFocus = useCallback(() => { requestAnimationFrame(() => latest.current.getEditor()?.focus()); }, []);

  const close = useCallback(() => {
    abort.current?.abort();
    abort.current = null;
    cancelAnimationFrame(frame.current);
    setStage({ kind: "closed" });
    setInput("");
    finishFocus();
  }, [setStage, finishFocus]);

  const fail = useCallback((message: string, setup = false, mode: AssistMode | null = null) => setStage({ kind: "error", message, setup, mode }), [setStage]);

  /** Sends one turn. `target` is reused when refining a proposal, otherwise captured now. */
  const send = useCallback(async (mode: AssistMode, message: string, opts: { target?: Target; history?: CellTurnBody["history"]; attempts?: CellTurnBody["attempts"] } = {}) => {
    if (abort.current) return;
    const cur = latest.current;
    if (!cur.language) return;
    const target = opts.target ?? capture(cur.getEditor(), cur.cell);
    if (mode !== "sql" && !target.text.trim()) { fail("There is no code in this cell to work on.", false, mode); return; }
    if (target.text.length > MAX_CODE_CHARS) {
      fail(`This ${target.scope === "selection" ? "selection" : "cell"} is longer than ${MAX_CODE_CHARS.toLocaleString("en-US")} characters. Select the part you want help with.`, false, mode);
      return;
    }
    const controller = new AbortController();
    abort.current = controller;
    setStage({ kind: "working", mode, text: "", status: null, target });
    if (mode === "explain" || mode === "diagnose") setInput("");
    pendingText.current = "";
    const error = failedOutput(cur.cell);
    const body: CellTurnBody = {
      mode, message, engine: cur.engine, language: cur.language, current_sql: target.text,
      cell: { index: cur.index, language: cur.language }, context_cells: cur.getContext(),
      last_result: error ? { error } : null, history: opts.history ?? [], attempts: opts.attempts ?? [], model: cur.model,
    };
    let final: CellTurnFinal | null = null;
    let streamError: { message: string; setup: boolean } | null = null;
    const flush = () => {
      frame.current = 0;
      setStageState((s) => {
        if (s.kind !== "working") return s;
        const next = { ...s, text: pendingText.current };
        stageRef.current = next;
        return next;
      });
    };
    try {
      await streamCellTurn(body, (e) => {
        if (controller.signal.aborted) return;
        if (e.type === "token") {
          pendingText.current += e.text;
          if (!frame.current) frame.current = requestAnimationFrame(flush);
        } else if (e.type === "status") {
          setStageState((s) => { if (s.kind !== "working") return s; const next = { ...s, status: e.message }; stageRef.current = next; return next; });
        } else if (e.type === "final") final = e;
        else streamError = { message: e.message, setup: e.setup };
      }, controller.signal);
    } catch (e) {
      if (controller.signal.aborted) return;
      abort.current = null;
      cancelAnimationFrame(frame.current);
      fail(e instanceof Error ? e.message : String(e), false, mode);
      return;
    }
    if (controller.signal.aborted) return;
    abort.current = null;
    cancelAnimationFrame(frame.current);
    if (streamError) { const { message: m, setup } = streamError; fail(m, setup, mode); return; }
    if (!final) { fail("The assistant stopped before it finished. Try again.", false, mode); return; }
    const done: CellTurnFinal = final;
    const prose = (done.explanation || done.text || "").trim();
    if (!done.text.trim()) { fail("The model returned an empty reply.", false, mode); return; }
    if (mode === "explain" || mode === "diagnose") {
      setStage({ kind: "answer", mode, message, target, text: done.text.trim(), model: done.model, note: null });
      return;
    }
    const raw = cur.language === "sql" ? (done.sql ?? done.code) : (done.code ?? done.sql);
    if (!raw || !raw.trim()) {
      setStage({ kind: "answer", mode, message, target, text: prose, model: done.model, note: done.reason });
      return;
    }
    const newText = tidy(raw, target.text);
    if (sameCode(newText, target.text)) {
      setStage({ kind: "answer", mode, message, target, text: prose || "The code already does what you asked.", model: done.model, note: "Vyx suggested no change to the code." });
      return;
    }
    const warning = done.refused ? `This will be refused when it runs: ${done.refusal ?? "blocked by environment or data policy"}`
      : !done.valid && done.validation_error ? `Vyx could not validate this code: ${done.validation_error}` : null;
    setStage({ kind: "proposal", mode, message, target, newText, reply: { code: raw, explanation: prose, model: done.model, warning } });
  }, [fail, setStage]);

  const open = useCallback((mode: AssistMode = "sql") => {
    const cur = latest.current;
    if (!cur.language || abort.current) return;
    if (mode === "sql") {
      setStage({ kind: "prompt" });
      return;
    }
    void send(mode, "");
  }, [send, setStage]);

  const cellId = p.cell.id;
  useEffect(() => {
    if (!language) return;
    handles.set(cellId, open);
    return () => { if (handles.get(cellId) === open) handles.delete(cellId); };
  }, [cellId, language, open]);
  useEffect(() => () => { abort.current?.abort(); cancelAnimationFrame(frame.current); }, []);

  const historyOf = (s: Stage): CellTurnBody["history"] => {
    if (s.kind === "proposal") return [{ role: "user", content: s.message || s.mode }, { role: "assistant", content: s.reply.code ? `\`\`\`\n${s.reply.code}\n\`\`\`\n${s.reply.explanation}` : s.reply.explanation }];
    if (s.kind === "answer") return [{ role: "user", content: s.message || s.mode }, { role: "assistant", content: s.text }];
    return [];
  };

  const submit = useCallback(() => {
    const cur = latest.current;
    const text = cur.input.trim();
    const s = stageRef.current;
    if (!cur.language || abort.current) return;
    const slash = /^(\/\w+)\s*([\s\S]*)$/.exec(text);
    if (slash) {
      const cmd = SLASH_COMMANDS.find((c) => c.command === slash[1].toLowerCase());
      if (!cmd || (cmd.sqlOnly && cur.language !== "sql")) {
        fail(cmd ? `${cmd.command} only works in SQL cells.` : `Unknown command ${slash[1]}. Available: ${SLASH_COMMANDS.filter((c) => !c.sqlOnly || cur.language === "sql").map((c) => c.command).join(", ")}.`, false, null);
        return;
      }
      if (cmd.mode === null) {
        const target = capture(cur.getEditor(), cur.cell);
        const formatted = formatSql(target.text);
        if (!target.text.trim()) { fail("There is no code in this cell to work on.", false, null); return; }
        if (formatted === target.text.trim()) { setStage({ kind: "answer", mode: "sql", message: text, target, text: "This SQL is already formatted.", model: "", note: null }); return; }
        setStage({ kind: "proposal", mode: "sql", message: text, target, newText: formatted, reply: { code: formatted, explanation: "Formatted with the notebook SQL formatter. No model was used.", model: "", warning: null } });
        return;
      }
      void send(cmd.mode, slash[2].trim());
      return;
    }
    if (!text) return;
    const refine = s.kind === "proposal" || (s.kind === "answer" && s.mode !== "explain" && s.mode !== "diagnose");
    if (!refine || (s.kind !== "proposal" && s.kind !== "answer")) { void send("sql", text); return; }
    const now = cur.getEditor()?.getModel()?.getValue() ?? cur.cell.source;
    void send("sql", text, { target: now === s.target.base ? s.target : undefined, history: historyOf(s) });
  }, [fail, send, setStage]);

  const regenerate = useCallback(() => {
    const s = stageRef.current;
    if (s.kind !== "proposal" || abort.current) return;
    const error = failedOutput(latest.current.cell);
    const attempts = s.mode === "fix" || s.mode === "sql" ? [{ sql: s.reply.code, error: error ?? "The result was not what the user wanted." }] : [];
    const now = latest.current.getEditor()?.getModel()?.getValue() ?? latest.current.cell.source;
    // When the cell changed since the proposal, the old target no longer matches: read the cell again.
    void send(s.mode, s.message, { target: now === s.target.base ? s.target : undefined, attempts });
  }, [send]);

  const stop = useCallback(() => {
    const s = stageRef.current;
    if (s.kind !== "working") return;
    abort.current?.abort();
    abort.current = null;
    cancelAnimationFrame(frame.current);
    setStage(s.mode === "sql" || latest.current.input.trim() ? { kind: "prompt" } : { kind: "closed" });
    finishFocus();
  }, [setStage, finishFocus]);

  const accept = useCallback((andRun = false) => {
    const s = stageRef.current;
    if (s.kind !== "proposal") return;
    const cur = latest.current;
    const ed = cur.getEditor();
    const model = ed?.getModel() ?? null;
    const now = model ? model.getValue() : cur.cell.source;
    if (now !== s.target.base) { fail("The cell changed after this suggestion was made. Regenerate it.", false, s.mode); return; }
    const { start, end, prefix } = s.target;
    if (ed && model) {
      const a = model.getPositionAt(start);
      const b = model.getPositionAt(end);
      ed.pushUndoStop();
      ed.executeEdits("vyx", [{ range: { startLineNumber: a.lineNumber, startColumn: a.column, endLineNumber: b.lineNumber, endColumn: b.column }, text: prefix + s.newText, forceMoveMarkers: true }]);
      ed.pushUndoStop();
    } else {
      cur.change(s.target.base.slice(0, start) + prefix + s.newText + s.target.base.slice(end));
    }
    setStage({ kind: "closed" });
    setInput("");
    if (andRun) requestAnimationFrame(() => latest.current.run()); else finishFocus();
  }, [fail, setStage, finishFocus]);

  const fixFromAnswer = useCallback(() => {
    const s = stageRef.current;
    void send("fix", "", s.kind === "answer" ? { history: historyOf(s) } : {});
  }, [send]);

  const stale = stage.kind === "proposal" && (p.getEditor()?.getModel()?.getValue() ?? p.cell.source) !== stage.target.base;
  return { stage, language, input, setInput, stale, hasError: !!p.cell.output?.error, open, submit, regenerate, stop, accept, close, fixFromAnswer };
}
