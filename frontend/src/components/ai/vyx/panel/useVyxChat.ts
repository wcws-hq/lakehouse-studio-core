// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { formatSql } from "@/components/sql/formatSql";
import { useAiStatus } from "../../useAiStatus";
import { useStored } from "../ui";
import {
  KEY_ATTEMPTS, KEY_READONLY, classifySql, createChat, forgetChat, getChat, latestChat, readChatMap, rememberChat, saveChat, saveChatOnUnload, streamTurn, type Reference,
  type TurnBody,
} from "./api";
import { DEFAULT_MAX_ATTEMPTS, fixQueryParameters, historyPayload, lastResultPayload, mentionsIn, newId, parseCommand, queryMentionsIn, runSummary, sqlKey } from "./logic";
import type {
  Attachments, Chat, ClassifyResult, Decision, PanelMessage, PanelSettings, RunOutcome, StopReason, TurnEvent, TurnFinal, TurnMode, VyxEditorBridge,
} from "./types";

type Draft<M = PanelMessage> = M extends PanelMessage ? Omit<M, "id" | "ts"> : never;
type SendInput = { text: string; mode: TurnMode; attached: Attachments };
type TurnResult = { ok: true; final: TurnFinal } | { ok: false };

type CardPatch = Partial<Draft<Extract<PanelMessage, { type: "permission_request" | "editor_write" }>>>;

/** Everything an agent run writes goes through this, so a run whose chat was deleted or left can no longer touch the transcript or the status line. */
type Out = {
  ctl: AbortController;
  add(d: Draft): string;
  patch(id: string, p: CardPatch): void;
  stopWith(reason: StopReason, text: string): void;
  phase(text: string | null): void;
  live(text: string | null): void;
};

/** Chats of tabs that have no saved query yet. Saved queries keep theirs in localStorage. */
const unsavedTabChats = new Map<string, string>();

const SAVE_DELAY_MS = 600;
const REPEATED = "The model proposed SQL it had already tried, so Vyx stopped instead of looping.";
const MAX_FOUND = 25;
const MAX_REFERENCES = 6;
const MAX_REFERENCE_CHARS = 12000;
const LOAD_TIMEOUT_MS = 12000;

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

const isAbort = (e: unknown) => e instanceof DOMException && e.name === "AbortError";

/** Everything the panel shows and does for one tab: transcript, persistence and the client-driven agent loop. */
export function useVyxChat(bridge: VyxEditorBridge) {
  const aiStatus = useAiStatus();
  const [messages, setMessages] = useState<PanelMessage[]>([]);
  const [chatId, setChatId] = useState<string | null>(null);
  const [allowAll, setAllowAllState] = useState(false);
  const [live, setLive] = useState<string | null>(null);
  const [phase, setPhase] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadKey, setLoadKey] = useState(0);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [setupNeeded, setSetupNeeded] = useState(false);
  const [maxAttempts, setMaxAttempts] = useStored<number>(KEY_ATTEMPTS, DEFAULT_MAX_ATTEMPTS);
  const [alwaysReadOnly, setAlwaysReadOnly] = useStored<boolean>(KEY_READONLY, false);

  const bridgeRef = useRef(bridge);
  const messagesRef = useRef<PanelMessage[]>([]);
  const chatIdRef = useRef<string | null>(null);
  const creating = useRef<Promise<string> | null>(null);
  const allowAllRef = useRef(false);
  const maxRef = useRef(maxAttempts);
  const readOnlyRef = useRef(alwaysReadOnly);
  const abortRef = useRef<AbortController | null>(null);
  const busyRef = useRef(false);
  const pending = useRef<{ id: string; resolve: (d: Decision) => void } | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const detached = useRef(new WeakSet<AbortController>());
  const sideRuns = useRef(new Set<AbortController>());
  const contextRef = useRef({ query_id: bridge.queryId, tab_name: bridge.queryName });

  useEffect(() => {
    bridgeRef.current = bridge;
    maxRef.current = maxAttempts;
    readOnlyRef.current = alwaysReadOnly;
  });

  const remember = useCallback((id: string | "") => {
    const b = bridgeRef.current;
    if (b.queryId) rememberChat(b.queryId, id);
    else if (id) unsavedTabChats.set(b.tabId, id);
    else unsavedTabChats.delete(b.tabId);
  }, []);

  const ensureChat = useCallback((): Promise<string> => {
    if (chatIdRef.current) return Promise.resolve(chatIdRef.current);
    creating.current ??= createChat(contextRef.current).then((c) => {
      chatIdRef.current = c.id;
      setChatId(c.id);
      remember(c.id);
      return c.id;
    }).finally(() => { creating.current = null; });
    return creating.current;
  }, [remember]);

  /** Saves the transcript now. Saves run one after another so an older transcript never lands after a newer one. */
  const flush = useCallback((): Promise<void> => {
    clearTimeout(timer.current);
    timer.current = undefined;
    if (messagesRef.current.length === 0 && !chatIdRef.current) return Promise.resolve();
    const run = async () => {
      const id = await ensureChat();
      const settings: PanelSettings = { allow_all: allowAllRef.current };
      await saveChat(id, messagesRef.current, settings);
      setSaveError(null);
    };
    const next = queue.current.catch(() => undefined).then(run).catch((e: unknown) => setSaveError(errorText(e)));
    queue.current = next;
    return next;
  }, [ensureChat]);

  const scheduleSave = useCallback(() => {
    clearTimeout(timer.current);
    timer.current = window.setTimeout(() => { void flush(); }, SAVE_DELAY_MS);
  }, [flush]);

  const commit = useCallback((fn: (m: PanelMessage[]) => PanelMessage[]) => {
    messagesRef.current = fn(messagesRef.current);
    setMessages(messagesRef.current);
    scheduleSave();
  }, [scheduleSave]);

  const add = useCallback((d: Draft): string => {
    const id = newId();
    commit((ms) => [...ms, { ...d, id, ts: Date.now() } as PanelMessage]);
    return id;
  }, [commit]);

  const patch = useCallback((id: string, p: Partial<Draft<Extract<PanelMessage, { type: "permission_request" | "editor_write" }>>>) => {
    commit((ms) => ms.map((m) => (m.id === id ? ({ ...m, ...p } as PanelMessage) : m)));
  }, [commit]);

  const makeOut = useCallback((ctl: AbortController): Out => {
    const attached = () => !detached.current.has(ctl);
    return {
      ctl,
      add: (d) => (attached() ? add(d) : ""),
      patch: (id, p) => { if (attached()) patch(id, p); },
      stopWith: (reason, text) => { if (attached()) add({ type: "stopped", reason, text }); },
      phase: (t) => { if (attached()) setPhase(t); },
      live: (t) => { if (attached()) setLive(t); },
    };
  }, [add, patch]);

  const setAllowAll = useCallback((v: boolean) => {
    allowAllRef.current = v;
    setAllowAllState(v);
    scheduleSave();
  }, [scheduleSave]);

  const apply = useCallback((chat: Chat | null) => {
    // A card that was waiting when the page closed can no longer be answered.
    const ms = (chat?.messages ?? []).map((m) => (m.type === "permission_request" && m.decision === "pending" ? { ...m, decision: "expired" as const } : m));
    messagesRef.current = ms;
    chatIdRef.current = chat?.id ?? null;
    allowAllRef.current = chat?.settings?.allow_all === true;
    setMessages(ms);
    setChatId(chat?.id ?? null);
    setAllowAllState(allowAllRef.current);
  }, []);

  // The newest chat of this tab's query shows up again after a reload or a re-open. A load that never answers ends in an error with Retry; the composer stays usable.
  useEffect(() => {
    let alive = true;
    const b = bridgeRef.current;
    const load = async (): Promise<Chat | null> => {
      const remembered = b.queryId ? readChatMap()[b.queryId] : unsavedTabChats.get(b.tabId);
      if (remembered) {
        try { return await getChat(remembered); } catch { return null; }
      }
      return remembered === undefined && b.queryId ? latestChat(b.queryId) : null;
    };
    const slow = new Promise<never>((_, reject) => { window.setTimeout(() => reject(new Error("Loading the chat took too long.")), LOAD_TIMEOUT_MS); });
    Promise.race([load(), slow]).then((chat) => {
      if (alive) { apply(chat); setLoading(false); }
    }).catch((e: unknown) => { if (alive) { setLoadError(errorText(e)); setLoading(false); } });
    return () => { alive = false; };
  }, [apply, loadKey]);

  const retryLoad = useCallback(() => {
    setLoadError(null);
    setLoading(true);
    setLoadKey((n) => n + 1);
  }, []);

  // A query that was saved after the chat began keeps its chat.
  useEffect(() => {
    if (bridge.queryId && chatId) rememberChat(bridge.queryId, chatId);
  }, [bridge.queryId, chatId]);

  useEffect(() => {
    const side = sideRuns.current;
    const onHide = () => {
      if (chatIdRef.current && messagesRef.current.length) saveChatOnUnload(chatIdRef.current, messagesRef.current, { allow_all: allowAllRef.current });
    };
    window.addEventListener("pagehide", onHide);
    return () => {
      window.removeEventListener("pagehide", onHide);
      abortRef.current?.abort();
      side.forEach((c) => c.abort());
      void flush();
    };
  }, [flush]);

  const decide = useCallback((id: string, decision: Decision) => {
    if (pending.current?.id !== id) return;
    pending.current.resolve(decision);
  }, []);

  /** Shows a permission card and waits for the answer. Aborting the run answers "cancelled". */
  const askPermission = useCallback((sql: string, cls: ClassifyResult, note: string | null, out: Out): Promise<Decision> => {
    const { signal } = out.ctl;
    const id = out.add({ type: "permission_request", sql, kind: cls.kind, statements: cls.statements, decision: "pending", note });
    return new Promise<Decision>((resolve) => {
      const finish = (d: Decision) => {
        pending.current = null;
        signal.removeEventListener("abort", onAbort);
        out.patch(id, { decision: d });
        resolve(d);
      };
      const onAbort = () => finish("cancelled");
      pending.current = { id, resolve: finish };
      if (signal.aborted) onAbort(); else signal.addEventListener("abort", onAbort, { once: true });
    });
  }, []);

  const classify = useCallback(async (sql: string, signal: AbortSignal): Promise<{ cls: ClassifyResult; note: string | null }> => {
    try {
      const cls = await classifySql(sql, bridgeRef.current.engine, signal);
      return { cls, note: cls.parse_ok ? null : "This SQL could not be parsed, so it is treated as a write." };
    } catch (e) {
      if (isAbort(e)) throw e;
      // Without a classification nothing is known about the statement: ask like for a write.
      return {
        cls: { kind: "write", statements: [{ text: sql, kind: "UNKNOWN", write: true }], parse_ok: false, refused: false, refusal: null },
        note: `Vyx could not check what this SQL does (${errorText(e)}), so it is treated as a write.`,
      };
    }
  }, []);

  const turn = useCallback(async (body: TurnBody, out: Out, showTokens: boolean): Promise<TurnResult> => {
    let final: TurnFinal | null = null;
    let failed: Extract<TurnEvent, { type: "error" }> | null = null;
    let text = "";
    out.live(showTokens ? "" : null);
    try {
      await streamTurn(body, (e) => {
        if (e.type === "token") { text += e.text; if (showTokens) out.live(text); }
        else if (e.type === "status") { text = ""; out.live(showTokens ? "" : null); out.phase(e.message); }
        else if (e.type === "final") final = e;
        else failed = e;
      }, out.ctl.signal);
    } catch (e) {
      if (isAbort(e)) return { ok: false };
      failed = { type: "error", status: 0, message: errorText(e), setup: false };
    } finally {
      out.live(null);
    }
    const err = failed as Extract<TurnEvent, { type: "error" }> | null;
    if (err) {
      if (err.setup) { setSetupNeeded(true); aiStatus.reload(); }
      out.add({ type: "error", text: err.message, setup: err.setup });
      return { ok: false };
    }
    if (!final) {
      out.add({ type: "error", text: "The model stopped without an answer. Try again.", setup: false });
      return { ok: false };
    }
    return { ok: true, final };
  }, [aiStatus]);

  const finishRun = useCallback((ctl: AbortController) => {
    if (detached.current.has(ctl)) return;
    if (abortRef.current === ctl) abortRef.current = null;
    busyRef.current = false;
    setBusy(false);
    setPhase(null);
    setLive(null);
    void flush();
  }, [flush]);

  const execute = useCallback(async (sql: string): Promise<RunOutcome> => {
    try { return await bridgeRef.current.run(sql); } catch (e) { return { ok: false, error: errorText(e) }; }
  }, []);

  /**
   * Writes the SQL to the editor, gets permission, runs it and repairs failures, until it ran, the cap was hit,
   * the model repeated itself, the environment refused it or the user stopped.
   */
  const drive = useCallback(async (first: TurnFinal, out: Out, ctx: { mentions: string[]; references: Reference[]; tried: Set<string>; scope: string | undefined }) => {
    const { add, stopWith, phase: setPhase } = out;
    const { signal } = out.ctl;
    const attempts: { sql: string; error: string }[] = [];
    let final = first;
    let fixes = 0;
    let emptyRetried = false;
    let grantedForRun = false;
    let target = ctx.scope;

    for (;;) {
      const sql = final.sql ?? "";
      if (signal.aborted) return stopWith("user", "Stopped.");
      if (final.refused) return stopWith("refused", final.refusal ?? "The environment does not allow this statement.");
      ctx.tried.add(sqlKey(sql));
      const b = bridgeRef.current;
      const previous = b.getFullSql();
      b.writeSql(sql, { target });
      add({ type: "editor_write", sql, previous, after: b.getFullSql(), undone: false });
      if (target !== undefined) target = sql;

      let failure: { error: string; status: number | null } | null = null;
      // A write the model validator refuses to author (DROP, ...) still goes to the user's explicit approval card; only unparseable or unsafe SQL is bounced back for a fix.
      const needsApproval = final.kind === "write" && final.statements.length > 0;
      if (!final.valid && !needsApproval) {
        failure = { error: final.validation_error ?? "The SQL did not pass validation.", status: null };
        add({ type: "run_error", sql, error: failure.error, status: null });
      } else {
        setPhase("Checking the statement");
        let checked: { cls: ClassifyResult; note: string | null };
        try { checked = await classify(sql, signal); } catch { return stopWith("user", "Stopped."); }
        const { cls, note } = checked;
        if (cls.refused) {
          add({ type: "permission_request", sql, kind: cls.kind, statements: cls.statements, decision: "refused", note: cls.refusal });
          return stopWith("refused", cls.refusal ?? "This environment does not allow that kind of statement, so Vyx did not run it.");
        }

        let decision: Decision;
        if (cls.kind === "read" && allowAllRef.current) decision = "auto_chat";
        else if (cls.kind === "read" && readOnlyRef.current) decision = "auto_readonly";
        else if (cls.kind === "read" && grantedForRun) decision = "auto_turn";
        else {
          setPhase("Waiting for your permission");
          decision = await askPermission(sql, cls, note, out);
          if (decision === "allow_chat") setAllowAll(true);
          if (decision === "allow_readonly") setAlwaysReadOnly(true);
        }
        if (decision === "auto_chat" || decision === "auto_readonly" || decision === "auto_turn") {
          add({ type: "permission_request", sql, kind: cls.kind, statements: cls.statements, decision, note });
        }
        if (decision === "cancelled") return stopWith("user", "Stopped.");
        if (decision === "declined") return stopWith("declined", "The SQL is in the editor. Run it yourself when you are ready.");
        if (cls.kind === "read") grantedForRun = true;

        setPhase("Running the query");
        const r = await execute(sql);
        if (signal.aborted) return stopWith("user", "Stopped.");
        if (r.ok) {
          add({ type: "run_result", sql, columns: r.columns, rowCount: r.rowCount, truncated: r.truncated, durationMs: r.durationMs, text: runSummary(r) });
          const suspicious = r.rowCount === 0 && cls.kind === "read" && !emptyRetried && fixes < maxRef.current;
          if (!suspicious) {
            if (fixes > 0) add({ type: "done", text: `Fixed after ${fixes} attempt${fixes === 1 ? "" : "s"}.` });
            return;
          }
          emptyRetried = true;
          failure = { error: "The query ran but returned no rows. Check the filters, joins and literal values against the real data. If the question can have an empty answer, keep the query and say so.", status: null };
        } else {
          add({ type: "run_error", sql, error: r.error, status: r.status ?? null });
          // The statement never reached the engine (missing parameter values, no compute): another model attempt cannot help.
          if (r.notRun) return stopWith("error", r.error);
          if (r.status === 403) return stopWith("governance", "The environment denied this statement. Vyx does not work around that, so it stopped. Change the request or ask an administrator for access.");
          failure = { error: r.error, status: r.status ?? null };
        }
      }

      attempts.push({ sql, error: failure.error });
      if (fixes >= maxRef.current) return stopWith("max_attempts", `Stopped after ${fixes} fix attempt${fixes === 1 ? "" : "s"}. The last problem was: ${failure.error}`);
      fixes += 1;
      setPhase(`Fixing the SQL (attempt ${fixes} of ${maxRef.current})`);
      const res = await turn({
        mode: "fix", message: "Fix the SQL so it runs and answers the request.", engine: b.engine, schema_name: b.schema || null, current_sql: sql,
        last_result: { columns: [], rows: [], row_count: 0, truncated: false, error: failure.error },
        history: historyPayload(messagesRef.current), attempts, mentions: ctx.mentions, references: ctx.references, model: null,
      }, out, false);
      if (!res.ok) return signal.aborted ? stopWith("user", "Stopped.") : undefined;
      if (res.final.refused) return stopWith("refused", res.final.refusal ?? "The environment does not allow this statement.");
      if (!res.final.sql) {
        if (res.final.text.trim()) add({ type: "assistant", text: res.final.text, sql: null, model: res.final.model, tables: res.final.tables });
        return stopWith("no_sql", "The model did not return a corrected query, so Vyx stopped.");
      }
      if (ctx.tried.has(sqlKey(res.final.sql))) return stopWith("repeated", REPEATED);
      add({ type: "fix_attempt", attempt: fixes, max: maxRef.current, sql: res.final.sql, error: failure.error, reason: res.final.reason, explanation: res.final.explanation });
      final = res.final;
    }
  }, [askPermission, classify, execute, setAllowAll, setAlwaysReadOnly, turn]);

  const send = useCallback(async ({ text, mode, attached }: SendInput) => {
    if (busyRef.current || !text.trim()) return;
    busyRef.current = true;
    setBusy(true);
    const ctl = new AbortController();
    abortRef.current = ctl;
    const out = makeOut(ctl);
    const { add, stopWith, phase: setPhase } = out;
    const b = bridgeRef.current;
    contextRef.current = { query_id: b.queryId, tab_name: b.queryName };
    const mentions = mentionsIn(text, b.tables());
    const references: Reference[] = queryMentionsIn(text, b.queries()).slice(0, MAX_REFERENCES).map((q) => ({ name: q.name, text: q.statement.slice(0, MAX_REFERENCE_CHARS) }));
    const withQuery = attached.query || mode === "fix" || mode === "optimize" || mode === "comment" || mode === "explain" || mode === "diagnose";
    const currentSql = withQuery ? b.getSql() : "";
    // When the model only saw the selection, its answer replaces only the selection.
    const scope = withQuery && b.hasSelection() ? currentSql : undefined;
    const lastResult = b.lastResult();
    const history = historyPayload(messagesRef.current);
    add({ type: "user", text, mode, mentions: [...mentions, ...references.map((r) => r.name)], attached: [...(attached.query ? ["query" as const] : []), ...(attached.results ? ["results" as const] : [])] });
    setPhase(mode === "explain" || mode === "diagnose" ? "Thinking" : "Writing");
    try {
      const attempts = mode === "fix" && lastResult?.error ? [{ sql: currentSql, error: lastResult.error }] : [];
      const res = await turn({
        mode, message: text, engine: b.engine, schema_name: b.schema || null, current_sql: currentSql,
        last_result: attached.results || mode === "fix" || mode === "diagnose" ? lastResultPayload(lastResult) : null, history, attempts, mentions, references, model: null,
      }, out, true);
      if (!res.ok) { if (ctl.signal.aborted) stopWith("user", "Stopped."); return; }
      const { final } = res;
      add({ type: "assistant", text: final.text, sql: final.sql, model: final.model, tables: final.tables });
      if (!final.sql || mode === "explain" || mode === "diagnose") return;
      if (mode === "optimize" || mode === "comment") {
        if (final.refused) return stopWith("refused", final.refusal ?? "The environment does not allow this statement.");
        const previous = b.getFullSql();
        b.writeSql(final.sql, { target: scope });
        add({ type: "editor_write", sql: final.sql, previous, after: b.getFullSql(), undone: false });
        return;
      }
      const tried = new Set<string>(mode === "fix" ? [sqlKey(currentSql)] : []);
      await drive(final, out, { mentions, references, tried, scope });
    } catch (e) {
      add({ type: "error", text: errorText(e), setup: false });
    } finally {
      finishRun(ctl);
    }
  }, [drive, finishRun, makeOut, turn]);

  /** A user pressed Run on SQL in an answer or a card: classify, ask only for writes, run, record the outcome. No repair loop. */
  const runSql = useCallback(async (sql: string) => {
    if (busyRef.current || !sql.trim()) return;
    busyRef.current = true;
    setBusy(true);
    const ctl = new AbortController();
    abortRef.current = ctl;
    const out = makeOut(ctl);
    const { add, stopWith, phase: setPhase } = out;
    try {
      setPhase("Checking the statement");
      const { cls, note } = await classify(sql, ctl.signal);
      if (cls.refused) {
        add({ type: "permission_request", sql, kind: cls.kind, statements: cls.statements, decision: "refused", note: cls.refusal });
        return stopWith("refused", cls.refusal ?? "This environment does not allow that kind of statement, so Vyx did not run it.");
      }
      if (cls.kind === "write") {
        setPhase("Waiting for your permission");
        const d = await askPermission(sql, cls, note, out);
        if (d === "cancelled") return stopWith("user", "Stopped.");
        if (d !== "allow_once") return stopWith("declined", "Nothing was run.");
      }
      setPhase("Running the query");
      const r = await execute(sql);
      if (r.ok) add({ type: "run_result", sql, columns: r.columns, rowCount: r.rowCount, truncated: r.truncated, durationMs: r.durationMs, text: runSummary(r) });
      else add({ type: "run_error", sql, error: r.error, status: r.status ?? null });
    } catch (e) {
      if (!isAbort(e)) add({ type: "error", text: errorText(e), setup: false });
    } finally {
      finishRun(ctl);
    }
  }, [askPermission, classify, execute, finishRun, makeOut]);

  /** /prettify and /fixQueryParameters change the editor themselves; the model is not asked. */
  const runLocal = useCallback((name: string, raw: string) => {
    if (busyRef.current) return;
    const b = bridgeRef.current;
    contextRef.current = { query_id: b.queryId, tab_name: b.queryName };
    add({ type: "user", text: raw, mode: "explain", mentions: [], attached: [] });
    const target = b.hasSelection() ? b.getSql() : undefined;
    const source = target ?? b.getFullSql();
    if (!source.trim()) { add({ type: "done", text: "The editor is empty, so there is nothing to change." }); return; }
    let next: string;
    let note = "";
    if (name === "prettify") {
      const formatted = formatSql(source);
      next = target === undefined ? formatted : formatted.replace(/\n$/, "");
    } else {
      const fixed = fixQueryParameters(source);
      if (fixed.count === 0) { add({ type: "done", text: "No {{parameter}} markers found in the query." }); return; }
      next = fixed.sql;
      note = `Replaced ${fixed.count} marker${fixed.count === 1 ? "" : "s"} with :name syntax. Enter the values in the parameter bar above the output.`;
    }
    if (next === source) { add({ type: "done", text: "The query is already formatted." }); return; }
    const previous = b.getFullSql();
    b.writeSql(next, { target });
    add({ type: "editor_write", sql: next, previous, after: b.getFullSql(), undone: false });
    if (note) add({ type: "done", text: note });
  }, [add]);

  /** /findTables and /findQueries: a card of matches from the catalog and the saved queries the editor already knows. */
  const runSearch = useCallback((name: string, term: string, raw: string) => {
    const b = bridgeRef.current;
    contextRef.current = { query_id: b.queryId, tab_name: b.queryName };
    add({ type: "user", text: raw, mode: "explain", mentions: [], attached: [] });
    if (!term) { add({ type: "error", text: `Add a search term, for example /${name} sales.`, setup: false }); return; }
    const words = term.toLowerCase().split(/\s+/).filter(Boolean);
    const matches = (s: string) => { const l = s.toLowerCase(); return words.every((w) => l.includes(w)); };
    if (name === "findTables") {
      const items = b.tables().filter((t) => matches(t.qualified)).slice(0, MAX_FOUND).map((t) => ({ label: t.qualified, hint: "Table", id: null }));
      add({ type: "search_results", kind: "tables", term, items });
    } else {
      const items = b.queries().filter((q) => matches(q.name) || matches(q.statement)).slice(0, MAX_FOUND)
        .map((q) => ({ label: q.name, hint: q.statement.split("\n").find((l) => l.trim())?.trim().slice(0, 80) ?? "Empty query", id: q.id }));
      add({ type: "search_results", kind: "queries", term, items });
    }
  }, [add]);

  /** /btw: a read-only question that runs beside the current run and never touches the editor. */
  const runSide = useCallback(async (question: string, raw: string) => {
    if (!question) { add({ type: "error", text: "Add a question, for example /btw what does this join do?", setup: false }); return; }
    const ctl = new AbortController();
    sideRuns.current.add(ctl);
    const out: Out = { ...makeOut(ctl), live: () => undefined, phase: () => undefined };
    const b = bridgeRef.current;
    const mentions = mentionsIn(question, b.tables());
    add({ type: "user", text: raw, mode: "explain", mentions, attached: [], side: true });
    try {
      const res = await turn({
        mode: "explain", message: question, engine: b.engine, schema_name: b.schema || null, current_sql: b.getSql(), last_result: null,
        history: historyPayload(messagesRef.current), attempts: [], mentions, references: [], model: null,
      }, out, false);
      if (res.ok) out.add({ type: "assistant", text: res.final.text, sql: null, model: res.final.model, tables: res.final.tables, side: true });
    } finally {
      sideRuns.current.delete(ctl);
    }
  }, [add, makeOut, turn]);

  /** Everything the composer sends: a command or a plain request. */
  const submit = useCallback((raw: string, attached: Attachments) => {
    const parsed = parseCommand(raw);
    if (!parsed) { void send({ text: raw, mode: "auto", attached }); return; }
    const { command, rest } = parsed;
    if (command.kind === "local") runLocal(command.name, raw);
    else if (command.kind === "search") runSearch(command.name, rest, raw);
    else if (command.kind === "side") void runSide(rest, raw);
    else void send({ text: rest || command.fallback, mode: command.mode, attached });
  }, [runLocal, runSearch, runSide, send]);

  const stop = useCallback(() => { abortRef.current?.abort(); }, []);

  const undo = useCallback((id: string) => {
    const m = messagesRef.current.find((x) => x.id === id);
    if (m?.type !== "editor_write" || m.undone || bridgeRef.current.getFullSql() !== (m.after ?? m.sql)) return;
    bridgeRef.current.writeSql(m.previous, { highlight: false });
    patch(id, { undone: true });
  }, [patch]);

  /** Cuts the running agent loop loose from the transcript: it is aborted and nothing it does afterwards is recorded. */
  const detach = useCallback(() => {
    const ctl = abortRef.current;
    if (!ctl) return;
    detached.current.add(ctl);
    ctl.abort();
    abortRef.current = null;
    pending.current = null;
    busyRef.current = false;
    setBusy(false);
    setPhase(null);
    setLive(null);
  }, []);

  /** Leaves the open chat for another one. A running loop is stopped once, in the chat it belongs to, and saved there. */
  const leaveChat = useCallback(async () => {
    if (abortRef.current) {
      pending.current?.resolve("cancelled");
      add({ type: "stopped", reason: "user", text: "Stopped." });
      detach();
    }
    await flush();
  }, [add, detach, flush]);

  const newChat = useCallback(async () => {
    await leaveChat();
    apply(null);
    remember("");
    setSetupNeeded(false);
  }, [apply, leaveChat, remember]);

  const openChat = useCallback(async (id: string) => {
    await leaveChat();
    const chat = await getChat(id);
    apply(chat);
    remember(chat.id);
  }, [apply, leaveChat, remember]);

  /** Drops the open chat without saving it again: it was deleted on the server. A running loop is aborted silently. */
  const dropOpenChat = useCallback(() => {
    detach();
    clearTimeout(timer.current);
    timer.current = undefined;
    apply(null);
    remember("");
  }, [apply, detach, remember]);

  /** The chat the user deleted from the history list: leave it if it is the open one. */
  const chatDeleted = useCallback((id: string) => {
    forgetChat(id);
    if (chatIdRef.current === id) dropOpenChat();
  }, [dropOpenChat]);

  const resetPermissions = useCallback(() => { setAllowAll(false); setAlwaysReadOnly(false); }, [setAllowAll, setAlwaysReadOnly]);

  return {
    messages, chatId, live, phase, busy, loading, loadError, saveError, allowAll, alwaysReadOnly, maxAttempts, setMaxAttempts,
    aiStatus: aiStatus.data, setupNeeded, send, submit, stop, decide, undo, runSql, newChat, openChat, chatDeleted, chatsCleared: dropOpenChat, resetPermissions, retryLoad,
  };
}
