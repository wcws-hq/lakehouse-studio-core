// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CheckCircle2, ChevronUp, History, Sparkles, XCircle } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { Badge, Button, Spinner, cx, toast, type MenuEntry } from "@/components/shell";
import { ConfirmDialog } from "@/components/workspace/BrowserDialogs";
import { AI_NAME } from "@/lib/brand";
import { changedLines } from "@/components/editor/lineDiff";
import type { QueryTab } from "@/components/editor/layoutModel";
import MonacoEditor, { EDITOR_FONT, EDITOR_PADDING_TOP, WRITTEN_CLASS, type CodeEditor } from "./MonacoEditor";
import ResultsPanel from "./ResultsPanel";
import Toolbar from "./Toolbar";
import ParamBar from "./ParamBar";
import VersionDiff from "./VersionDiff";
import VizEditor from "./viz/VizEditor";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { RenameVizDialog, ScheduleDialog, StartComputeDialog } from "./Dialogs";
import { useEditorCtx } from "./EditorContext";
import { normalizeConfig, VIZ_TYPES } from "./viz/model";
import { downloadText, safeFileName, toCsv, toJson, toTsv } from "@/components/grid";
import { detectParams, formatDuration, newRunId, paramIsEmpty, paramsFor } from "./format";
import { formatSql } from "./formatSql";
import { splitSql, statementAt } from "./splitSql";
import { useCatalog } from "./useCatalog";
import { isDirty, snapshot } from "./tabState";
import { startWarehouse, waitForRunning, type ComputeOption, type WarehouseRow } from "./useCompute";
import type { ExecResult, ParamType, ParamValue, StatementOutcome, Viz, VizType } from "./types";
import InlineAssist, { type InlineStart } from "@/components/ai/vyx/inline/InlineAssist";
import { postPanelRequest } from "@/components/ai/vyx/panel/requests";
import type { ExplainTarget } from "@/components/quality/explain/types";

// The plan viewer bundles the graph libraries, so it loads only when Explain is opened.
const ExplainDialog = dynamic(() => import("@/components/quality/explain/ExplainDialog"), { ssr: false });

const COMPACT_BELOW = 1060;
/** Under this width the toolbar drops the status and the three small toggles; the menu has the same actions. */
const TIGHT_BELOW = 800;
/** The editor with its parameter bar keeps at least this much height; the output area gives way first (a group split down is short). */
const MIN_EDITOR_H = 140;
const MIN_OUTPUT_H = 120;
const ASSISTANT = "assistant" as const;
const SQL_EDITOR_SOURCE = "SQL Editor";

const relative = (at: number) => {
  const s = Math.max(0, Math.round((Date.now() - at) / 1000));
  return s < 30 ? "Just now" : s < 3600 ? `${Math.round(s / 60)}m ago` : `${Math.round(s / 3600)}h ago`;
};

const PARAM_TOKENS = /'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\/\*[\s\S]*?\*\/|(?<![:\w)\]]):([A-Za-z_]\w*)(\.(?:min|max)\b)?/g;

/** Renames (or, with null, deletes) every :name marker, including a date range's :name.min and :name.max, outside strings and comments. */
function rewriteParam(sql: string, from: string, to: string | null): string {
  return sql.replace(PARAM_TOKENS, (m, name: string | undefined, part: string | undefined) => (name === from ? (to === null ? "" : `:${to}${part ?? ""}`) : m));
}

type Props = { tab: QueryTab; groupId: string; focused: boolean };

/** One editor group's body for its active query: toolbar, SQL editor, parameter bar and the output area. */
export default function QueryPane({ tab, groupId, focused }: Props) {
  const ctx = useEditorCtx();
  const { prefs, updatePrefs, runs, setRuns, compute, queries, patchTab } = ctx;
  const [hasSelection, setHasSelection] = useState(false);
  const [bottomH, setBottomH] = useState(384);
  /** Height of the editor, parameter bar and output area together; the output never takes more than this leaves for the editor. */
  const [bodyH, setBodyH] = useState(Number.POSITIVE_INFINITY);
  const [expanded, setExpanded] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [scheduleOpen, setScheduleOpen] = useState(false);
  const [vizDialog, setVizDialog] = useState<{ mode: "new"; type: VizType } | { mode: "edit"; id: string } | null>(null);
  const [renameViz, setRenameViz] = useState<string | null>(null);
  const [startDialog, setStartDialog] = useState<{ opt: ComputeOption; busy: boolean } | null>(null);
  const [explainTarget, setExplainTarget] = useState<ExplainTarget | null>(null);
  const [compact, setCompact] = useState(false);
  const [tight, setTight] = useState(false);
  const [confirm, setConfirm] = useState<{ title: string; body: string; action: string; run: () => void } | null>(null);
  const [inline, setInline] = useState<{ start: InlineStart | null; nonce: number; tabId: string; editor: CodeEditor } | null>(null);
  const [, setTick] = useState(0);
  const [contentLeft, setContentLeft] = useState(56);
  const editorRef = useRef<CodeEditor | null>(null);
  const written = useRef<ReturnType<CodeEditor["createDecorationsCollection"]> | null>(null);
  const writing = useRef(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const columnRef = useRef<HTMLDivElement>(null);
  const startResolver = useRef<((ok: boolean) => void) | null>(null);
  const controllers = useRef(new Map<string, AbortController>());
  const runIds = useRef(new Map<string, string>()); // the id of the statement each tab has in flight, for POST /api/sql/cancel
  const stops = useRef(new Map<string, Promise<boolean>>()); // whether the server confirmed it stopped that statement

  const computeKey = tab.compute ?? compute.defaultKey;
  const computeOpt: ComputeOption | null = useMemo(() => {
    const found = compute.find(computeKey);
    if (found) return found;
    if (computeKey.startsWith("engine:")) return { key: computeKey, kind: "engine", name: computeKey.slice(7), engine: computeKey.slice(7) };
    return null;
  }, [compute, computeKey]);
  const engine = computeOpt?.engine ?? "duckdb";
  const rawCatalog = useCatalog(engine, tab.schema);
  const catalog = useMemo(() => rawCatalog, [rawCatalog.schemas, rawCatalog.schemaRows, rawCatalog.tables, rawCatalog.error, rawCatalog.loading, rawCatalog.defaultSchema, rawCatalog.context]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = runs[tab.id];
  const paramNames = useMemo(() => detectParams(tab.statement), [tab.statement]);
  const activeCatalog = tab.catalog || catalog.schemaRows.find((r) => r.schema === catalog.defaultSchema)?.catalog || "";
  const savedQuery = queries?.find((q) => q.id === tab.queryId) ?? null;
  const compare = ctx.compare?.tabId === tab.id ? ctx.compare.version : null;

  useEffect(() => { if (focused) ctx.publishCatalog(catalog); }, [focused, catalog]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const column = columnRef.current;
    const body = bodyRef.current;
    if (!column || !body) return;
    const ro = new ResizeObserver(() => { setCompact(column.clientWidth < COMPACT_BELOW); setTight(column.clientWidth < TIGHT_BELOW); setBodyH(body.clientHeight); });
    ro.observe(column);
    ro.observe(body);
    return () => ro.disconnect();
  }, []);

  // keeps "Just now" style labels fresh
  useEffect(() => {
    const t = setInterval(() => setTick((n) => n + 1), 30_000);
    return () => clearInterval(t);
  }, []);

  // a written-by-assistant highlight belongs to one tab's text
  useEffect(() => { written.current?.clear(); }, [tab.id]);

  // ---------- running ----------

  function ensureRunning(opt: ComputeOption): Promise<boolean> {
    const w = opt.warehouse;
    if (!w) return Promise.resolve(true);
    return (async () => {
      const fresh = await api<WarehouseRow>(`/api/warehouses/${w.id}`);
      if (fresh.state === "Running") return true;
      if (fresh.state === "Starting") { await waitForRunning(w.id); void compute.reload(); return true; }
      const { promise, resolve } = Promise.withResolvers<boolean>();
      startResolver.current = resolve;
      setStartDialog({ opt, busy: false });
      return promise;
    })();
  }

  async function startAndRun() {
    if (!startDialog) return;
    setStartDialog({ ...startDialog, busy: true });
    try {
      await startWarehouse(startDialog.opt.warehouse!.id);
      toast.success(`${startDialog.opt.name} started`);
      void compute.reload();
      startResolver.current?.(true);
      setStartDialog(null);
    } catch (e) {
      toast.error(e);
      setStartDialog({ ...startDialog, busy: false });
    }
  }

  function cancelStart(other = false) {
    startResolver.current?.(false);
    setStartDialog(null);
    if (other) toast.info("Choose another compute resource in the toolbar, then run again.");
  }

  function selectedText(): string {
    const editor = editorRef.current;
    const sel = editor?.getSelection();
    return sel && !sel.isEmpty() ? (editor?.getModel()?.getValueInRange(sel) ?? "") : "";
  }

  /** Opens the plan viewer for the selection, or the statement at the cursor, on the tab's compute, schema and parameter values like Run does. */
  function openExplain() {
    const editor = editorRef.current;
    const pos = editor?.getPosition();
    const at = pos && editor?.getModel() ? statementAt(tab.statement, editor.getModel()!.getOffsetAt(pos)) : null;
    const text = (selectedText().trim() || at?.text || "").trim();
    if (!text) { toast.error("Nothing to explain. Type a SQL statement first."); return; }
    if (!computeOpt) { toast.error("Choose a compute resource in the toolbar first."); return; }
    const names = detectParams(text);
    const missing = names.filter((n) => paramIsEmpty(tab.params[n]));
    if (missing.length > 0) { toast.error(`Enter a value for ${missing.map((n) => `:${n}`).join(", ")} in the parameter bar above the output.`); return; }
    setExplainTarget({ statement: text, engine: computeOpt.engine, schema: tab.schema || null, params: Object.fromEntries(names.map((n) => [n, tab.params[n]])) });
  }

  /** Runs the selection, the statement at the cursor or the whole editor (or `opts.sql`); resolves with the outcomes, null when nothing ran. */
  async function execute(opts?: { limit?: number; download?: "csv" | "tsv" | "json"; sql?: string; source?: string }): Promise<StatementOutcome[] | null> {
    const id = tab.id;
    if (runs[id]?.status === "running") return null;
    const fail = (message: string, statement = ""): StatementOutcome[] => {
      const outcomes: StatementOutcome[] = [{ ok: false, statement, error: message, durationMs: 0, finishedAt: Date.now(), skipped: true }];
      setRuns((r) => ({ ...r, [id]: { status: "done", outcomes } }));
      return outcomes;
    };
    const selected = opts?.sql === undefined ? selectedText() : "";
    let statements: string[];
    if (opts?.sql !== undefined) statements = splitSql(opts.sql).map((s) => s.text);
    else if (selected.trim()) statements = splitSql(selected).map((s) => s.text);
    else if (prefs.runAll) statements = splitSql(tab.statement).map((s) => s.text);
    else {
      const editor = editorRef.current;
      const pos = editor?.getPosition();
      const at = pos && editor?.getModel() ? statementAt(tab.statement, editor.getModel()!.getOffsetAt(pos)) : null;
      statements = at ? [at.text] : [];
    }
    if (statements.length === 0) return fail("Nothing to run. Type a SQL statement first.");
    if (!computeOpt) return fail("Choose a compute resource in the toolbar first.");
    const missing = [...new Set(statements.flatMap(detectParams))].filter((n) => paramIsEmpty(tab.params[n]));
    if (missing.length > 0) return fail(`Enter a value for ${missing.map((n) => `:${n}`).join(", ")} in the parameter bar above the output.`);

    setRuns((r) => ({ ...r, [id]: { status: "running", startedAt: Date.now() } }));
    const controller = new AbortController();
    controllers.current.set(id, controller);
    const outcomes: StatementOutcome[] = [];
    try {
      if (!(await ensureRunning(computeOpt)) || controller.signal.aborted) {
        setRuns((r) => { const next = { ...r }; delete next[id]; return next; });
        return null;
      }
      const rowLimit = opts?.limit ?? prefs.limit;
      for (const text of statements) {
        const params = Object.fromEntries(detectParams(text).map((n) => [n, tab.params[n]]));
        const runId = newRunId();
        runIds.current.set(id, runId);
        const base = { statement: text, row_limit: rowLimit, schema_name: tab.schema || null, params, source: opts?.source ?? SQL_EDITOR_SOURCE, run_id: runId };
        const t0 = performance.now();
        try {
          const init = { method: "POST", body: JSON.stringify(computeOpt.warehouse ? base : { ...base, engine: computeOpt.engine }), signal: controller.signal, quiet: true };
          const result = await api<ExecResult>(computeOpt.warehouse ? `/api/warehouses/${computeOpt.warehouse.id}/execute` : "/api/sql/execute", init);
          outcomes.push({ ok: true, statement: text, result, finishedAt: Date.now(), ran: { engine: computeOpt.engine, warehouseId: computeOpt.warehouse?.id, schema: tab.schema || null, params } });
        } catch (e) {
          const cancelled = controller.signal.aborted;
          const stopped = cancelled ? await (stops.current.get(id) ?? Promise.resolve(false)) : false;
          const message = stopped ? "Cancelled. The statement was stopped on the compute."
            : cancelled ? "Stopped waiting for the result. A statement already sent to the compute may still finish there." : (e as Error).message;
          outcomes.push({ ok: false, statement: text, error: message, durationMs: Math.round(performance.now() - t0), finishedAt: Date.now(), status: e instanceof ApiError ? e.status : undefined, cancelled });
          break;
        }
      }
    } catch (e) {
      outcomes.push({ ok: false, statement: statements[0], error: (e as Error).message, durationMs: 0, finishedAt: Date.now(), status: e instanceof ApiError ? e.status : undefined });
    } finally {
      if (controllers.current.get(id) === controller) controllers.current.delete(id);
    }
    setRuns((r) => ({ ...r, [id]: { status: "done", outcomes } }));
    ctx.bumpHistory();
    void compute.reload();
    const last = [...outcomes].reverse().find((o) => o.ok && o.result.columns.length > 0);
    if (opts?.download && last?.ok) {
      const base = safeFileName(tab.name);
      if (opts.download === "csv") downloadText(`${base}.csv`, toCsv(last.result), "text/csv");
      else if (opts.download === "tsv") downloadText(`${base}.tsv`, toTsv(last.result), "text/tab-separated-values");
      else downloadText(`${base}.json`, toJson(last.result), "application/json");
    }
    return outcomes;
  }

  function cancel() {
    const runId = runIds.current.get(tab.id);
    if (runId) {
      stops.current.set(tab.id, api<{ cancelled: boolean }>("/api/sql/cancel", { method: "POST", body: JSON.stringify({ run_id: runId }), quiet: true }).then((r) => r.cancelled).catch(() => false));
    }
    controllers.current.get(tab.id)?.abort();
  }

  // ---------- saving ----------

  async function save() {
    const body = { statement: tab.statement, engine, schema_name: tab.schema || null, parameters: paramsFor(tab.statement, tab.params) };
    try {
      await api(`/api/queries/${tab.queryId}`, { method: "PATCH", body: JSON.stringify(body) });
      await api(`/api/query-assets/${tab.queryId}/compute`, { method: "PUT", body: JSON.stringify({ choice: computeKey }) });
      await api(`/api/query-assets/${tab.queryId}/versions`, { method: "POST", body: JSON.stringify({ statement: tab.statement }) });
      patchTab(tab.id, { saved: snapshot({ ...tab, compute: computeKey }), compute: computeKey });
      ctx.bumpVersions();
      ctx.reloadQueries();
      toast.success("Query saved");
    } catch (e) { toast.error(e); }
  }

  async function revertChanges() {
    try {
      const t = await ctx.loadSaved(tab.queryId);
      patchTab(tab.id, { statement: t.statement, schema: t.schema, params: t.params, compute: t.compute, saved: t.saved });
      toast.success("Reverted to the saved query");
    } catch (e) { toast.error(e); }
  }

  // ---------- editor helpers ----------

  const insertText = useCallback((text: string) => {
    const editor = editorRef.current;
    const sel = editor?.getSelection();
    if (!editor || !sel) return;
    editor.executeEdits("catalog", [{ range: sel, text, forceMoveMarkers: true }]);
    editor.focus();
  }, []);

  /** Replaces the whole editor text, or only the first occurrence of `target` (the selection or statement an answer was written for). */
  function writeSql(sql: string, highlight: boolean, target?: string) {
    const editor = editorRef.current;
    const model = editor?.getModel();
    if (!editor || !model) { patchTab(tab.id, { statement: sql }); return; }
    const prev = model.getValue();
    const hit = target ? model.findMatches(target, false, false, true, null, false, 1)[0] : undefined;
    writing.current = true;
    editor.executeEdits("assistant", [{ range: hit ? hit.range : model.getFullModelRange(), text: sql }]);
    editor.pushUndoStop();
    writing.current = false;
    written.current?.clear();
    if (highlight) {
      const lines = changedLines(prev, model.getValue());
      written.current = written.current ?? editor.createDecorationsCollection();
      written.current.set(lines.map((n) => ({ range: { startLineNumber: n, startColumn: 1, endLineNumber: n, endColumn: 1 }, options: { isWholeLine: true, className: WRITTEN_CLASS } })));
      if (lines[0]) editor.revealLineInCenterIfOutsideViewport(lines[0]);
    }
  }

  function trigger(action: string) {
    editorRef.current?.focus();
    editorRef.current?.trigger("menu", action, null);
  }

  function format() {
    const editor = editorRef.current;
    const model = editor?.getModel();
    if (!editor || !model) return;
    const sel = editor.getSelection();
    const range = sel && !sel.isEmpty() ? sel : model.getFullModelRange();
    editor.executeEdits("format", [{ range, text: formatSql(model.getValueInRange(range)).replace(/\n$/, sel && !sel.isEmpty() ? "" : "\n") }]);
  }

  function setParam(name: string, patch: Partial<ParamValue>) {
    const current = tab.params[name] ?? { type: "text" as ParamType, value: "" };
    patchTab(tab.id, { params: { ...tab.params, [name]: { ...current, ...patch } } });
  }

  function addParameter() {
    const taken = new Set(paramNames);
    let n = 1;
    while (taken.has(`param_${n}`)) n++;
    const name = `param_${n}`;
    // a marker glued to a word ("cnt:param_1") is not a parameter, so keep it apart from the text around the cursor
    const editor = editorRef.current;
    const model = editor?.getModel();
    const sel = editor?.getSelection();
    let marker = `:${name}`;
    if (model && sel) {
      const text = model.getValue();
      if (/[\w:]/.test(text[model.getOffsetAt(sel.getStartPosition()) - 1] ?? "")) marker = ` ${marker}`;
      if (/\w/.test(text[model.getOffsetAt(sel.getEndPosition())] ?? "")) marker = `${marker} `;
    }
    insertText(marker);
    setParam(name, { type: "text", value: "" });
  }

  function renameParam(from: string, to: string): string | null {
    if (!/^[A-Za-z_]\w*$/.test(to)) return "Use letters, digits and underscores, starting with a letter or underscore.";
    if (paramNames.includes(to)) return `A parameter named ${to} already exists.`;
    const text = rewriteParam(tab.statement, from, to);
    const params = { ...tab.params, [to]: tab.params[from] ?? { type: "text" as ParamType, value: "" } };
    delete params[from];
    patchTab(tab.id, { statement: text, params });
    return null;
  }

  function removeParam(name: string) {
    setConfirm({
      title: "Remove parameter", action: "Remove", body: `Remove :${name} from the SQL? Every use of it is deleted from the statement.`,
      run: () => {
        const params = { ...tab.params };
        delete params[name];
        patchTab(tab.id, { statement: rewriteParam(tab.statement, name, null), params });
      },
    });
  }

  function startDrag(e: React.MouseEvent) {
    e.preventDefault();
    const body = bodyRef.current;
    if (!body) return;
    const move = (ev: MouseEvent) => {
      const r = body.getBoundingClientRect();
      setBottomH(Math.round(Math.min(r.height - MIN_EDITOR_H, Math.max(MIN_OUTPUT_H, r.bottom - ev.clientY))));
    };
    const up = () => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  }

  function resizeByKey(e: React.KeyboardEvent) {
    const body = bodyRef.current;
    if (!body || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    e.preventDefault();
    const max = body.getBoundingClientRect().height - MIN_EDITOR_H;
    setBottomH(Math.round(Math.min(max, Math.max(MIN_OUTPUT_H, outputH + (e.key === "ArrowUp" ? 24 : -24)))));
  }

  // ---------- visualizations ----------

  async function saveViz(v: Pick<Viz, "type" | "config" | "name">) {
    if (!vizDialog) return;
    try {
      if (vizDialog.mode === "new") {
        const created = await api<Viz>(`/api/query-assets/${tab.queryId}/visualizations`, { method: "POST", body: JSON.stringify({ ...v, name: newVizName(v.type) }) });
        patchTab(tab.id, { vizs: [...tab.vizs, created], view: created.id });
      } else {
        const id = vizDialog.id;
        const next = await api<Viz>(`/api/query-assets/${tab.queryId}/visualizations/${id}`, { method: "PATCH", body: JSON.stringify({ type: v.type, config: v.config }) });
        patchTab(tab.id, { vizs: tab.vizs.map((x) => (x.id === id ? next : x)) });
      }
      setVizDialog(null);
      toast.success("Visualization saved");
    } catch (e) { toast.error(e); }
  }

  async function renameVizTo(id: string, name: string) {
    try {
      await api(`/api/query-assets/${tab.queryId}/visualizations/${id}`, { method: "PATCH", body: JSON.stringify({ name }) });
      patchTab(tab.id, { vizs: tab.vizs.map((v) => (v.id === id ? { ...v, name } : v)) });
      setRenameViz(null);
      toast.success("Visualization renamed");
    } catch (e) { toast.error(e); }
  }

  async function duplicateViz(id: string) {
    const src = tab.vizs.find((v) => v.id === id);
    if (!src) return;
    try {
      const created = await api<Viz>(`/api/query-assets/${tab.queryId}/visualizations`, { method: "POST", body: JSON.stringify({ name: `${src.name} copy`, type: src.type, config: src.config }) });
      patchTab(tab.id, { vizs: [...tab.vizs, created], view: created.id });
      toast.success("Visualization duplicated");
    } catch (e) { toast.error(e); }
  }

  function deleteViz(id: string) {
    const v = tab.vizs.find((x) => x.id === id);
    if (!v) return;
    const queryId = tab.queryId;
    setConfirm({
      title: "Delete visualization", action: "Delete", body: `Delete the visualization "${v.name}"?`,
      run: () => {
        api(`/api/query-assets/${queryId}/visualizations/${id}`, { method: "DELETE" })
          .then(() => {
            patchTab(tab.id, { vizs: tab.vizs.filter((x) => x.id !== id), view: tab.view === id ? "table" : tab.view });
            toast.success("Visualization deleted");
          })
          .catch((e) => toast.error(e));
      },
    });
  }

  const lastResult = (() => {
    if (run?.status !== "done") return null;
    for (let i = run.outcomes.length - 1; i >= 0; i--) {
      const o = run.outcomes[i];
      if (o.ok && o.result.columns.length > 0) return o.result;
    }
    return null;
  })();

  // the shell reaches the focused group through this handle (assistant bridge, catalog insertion)
  const latest = useRef({ execute, writeSql, insertText, lastResult, selectedText, tab });
  useEffect(() => { latest.current = { execute, writeSql, insertText, lastResult, selectedText, tab }; });
  useEffect(() => {
    ctx.registerApi(groupId, {
      getSelected: () => latest.current.selectedText(),
      hasSelection: () => latest.current.selectedText() !== "",
      // The Monaco model is always current; the tab text only catches up after the next render.
      getFull: () => editorRef.current?.getModel()?.getValue() ?? latest.current.tab.statement,
      writeSql: (sql, highlight, target) => latest.current.writeSql(sql, highlight, target),
      insertText: (text) => latest.current.insertText(text),
      run: (sql, source) => latest.current.execute({ sql, source }),
      lastResult: () => latest.current.lastResult,
    });
    return () => ctx.registerApi(groupId, null);
  }, [groupId]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------- Vyx: inline generate and quick actions ----------

  // an open inline prompt belongs to one tab's text
  if (inline && inline.tabId !== tab.id) setInline(null);

  /** Cmd+I and the Generate button: the prompt (or, for a quick action, the proposal) appears under the cursor. */
  function openInline(start: InlineStart | null = null) {
    const editor = editorRef.current;
    if (!editor?.getModel() || (inline && !start)) return;
    setInline({ start, nonce: Date.now(), tabId: tab.id, editor });
  }

  /** Explain answers in prose, so it goes to the chat panel; the other actions come back as an inline diff. */
  function assist(kind: "explain" | "optimize" | "comment" | "fix") {
    if (kind === "explain") {
      postPanelRequest({ text: "Explain the query in the editor.", mode: "explain", attached: { query: true, results: false } });
      ctx.setRightView(ASSISTANT);
      return;
    }
    const starts = {
      optimize: { mode: "optimize" as const, message: "Optimize this SQL.", label: "Optimize" },
      comment: { mode: "comment" as const, message: "Add comments to this SQL.", label: "Add comments" },
      fix: { mode: "fix" as const, message: "Fix the error in this SQL.", label: "Fix" },
    };
    openInline(starts[kind]);
  }

  /** Diagnose error and Fix under a failed result: the chat panel takes the error and the SQL, Fix goes through the permission and repair loop. */
  function askAboutError(mode: "diagnose" | "fix") {
    postPanelRequest(mode === "diagnose"
      ? { text: "Diagnose this error and explain how to fix it.", mode, attached: { query: true, results: true } }
      : { text: "Fix the error in this query.", mode, attached: { query: true, results: true } });
    ctx.setRightView(ASSISTANT);
  }

  function newVizName(type: VizType): string {
    const label = VIZ_TYPES.find((t) => t.type === type)?.label ?? "Chart";
    const same = tab.vizs.filter((v) => v.name.startsWith(label)).length;
    return same === 0 ? label : `${label} ${same + 1}`;
  }

  // ---------- derived view ----------

  const outcomes = run?.status === "done" ? run.outcomes : [];
  const lastOutcome = outcomes[outcomes.length - 1];
  const lastDuration = lastOutcome ? (lastOutcome.ok ? lastOutcome.result.duration_ms : lastOutcome.durationMs) : 0;
  const lastText = lastOutcome ? `${relative(lastOutcome.finishedAt)} (${lastDuration < 1000 ? "<1s" : formatDuration(lastDuration)})` : "";
  const status = run?.status === "running"
    ? <span title="Running"><Badge tone="info" icon={<Spinner size={12} />}>{compact ? "" : "Running"}</Badge></span>
    : lastOutcome ? (
      <span title={`${lastOutcome.ok ? "Last run succeeded" : "Last run failed"}: ${lastText}`}>
        <Badge tone={lastOutcome.ok ? "ok" : "err"} icon={lastOutcome.ok ? <CheckCircle2 /> : <XCircle />}>{compact ? "" : `${lastOutcome.ok ? "" : "Failed "}${lastText}`}</Badge>
      </span>
    ) : null;

  const runLabel = `${hasSelection ? "Run selected" : prefs.runAll ? "Run all" : "Run statement"} (${prefs.limit})`;
  const editorVisible = !expanded;
  const outputH = Math.max(MIN_OUTPUT_H, Math.min(bottomH, bodyH - MIN_EDITOR_H));
  const dirty = isDirty(tab);

  const toggleResults = () => { updatePrefs({ bottomOpen: !prefs.bottomOpen }); setExpanded(false); };
  const toggleComments = () => ctx.setRightView(ctx.rightView === "comments" ? null : "comments");

  const moreItems: MenuEntry[] = [
    { label: "Search actions", shortcut: "Cmd+Shift+P", onSelect: () => trigger("editor.action.quickCommand") },
    { type: "separator" },
    { label: "File", items: [
      { label: savedQuery?.favorite ? "Remove from favorites" : "Add to favorites", onSelect: () => ctx.fileOp("star", tab) },
      { label: "Share...", onSelect: () => setShareOpen(true) },
      { label: "Schedule...", onSelect: () => setScheduleOpen(true) },
      { label: "Clone...", onSelect: () => ctx.fileOp("clone", tab) },
      { label: "Rename...", onSelect: () => ctx.fileOp("rename", tab) },
      { label: "Move to trash", danger: true, onSelect: () => ctx.fileOp("trash", tab) },
      { type: "separator" },
      { label: "Revert changes", disabled: !dirty, onSelect: () => void revertChanges() },
      { label: "Copy query ID", onSelect: () => ctx.fileOp("copyId", tab) },
      { label: "Create alert", href: `/alerts?new=${tab.queryId}` },
    ] },
    { label: "Edit", items: [
      { label: "Undo", shortcut: "Cmd+Z", onSelect: () => trigger("undo") },
      { label: "Redo", shortcut: "Cmd+Shift+Z", onSelect: () => trigger("redo") },
      { label: "Format query", shortcut: "Cmd+Shift+F", onSelect: format },
      { label: "Add parameter...", onSelect: addParameter },
      { type: "separator" },
      { label: "Find...", shortcut: "Cmd+F", onSelect: () => trigger("actions.find") },
      { label: "Replace...", shortcut: "Cmd+Option+F", onSelect: () => trigger("editor.action.startFindReplace") },
    ] },
    { label: "View", items: [
      { label: "Workspace files panel", onSelect: () => updatePrefs({ left: prefs.left === "workspace" ? null : "workspace" }) },
      { label: "Catalog panel", onSelect: () => updatePrefs({ left: prefs.left === "catalog" ? null : "catalog" }) },
      { label: "Version history", onSelect: () => ctx.setRightView("versions") },
      { label: "Comments", onSelect: toggleComments },
      { label: prefs.bottomOpen ? "Hide results" : "Show results", onSelect: toggleResults },
      { type: "separator" },
      { label: "Clear outputs", onSelect: () => setRuns((r) => { const next = { ...r }; delete next[tab.id]; return next; }) },
    ] },
    { label: "Help", items: [{ label: "Keyboard shortcuts", onSelect: ctx.openShortcuts }] },
  ];

  const vizEditorDialog = vizDialog && lastResult && (() => {
    const existing = vizDialog.mode === "edit" ? tab.vizs.find((v) => v.id === vizDialog.id) : undefined;
    const type: VizType = existing?.type ?? (vizDialog.mode === "new" ? vizDialog.type : "bar");
    return (
      <VizEditor key={vizDialog.mode === "edit" ? vizDialog.id : "new"} initial={normalizeConfig(type, existing?.config, lastResult.columns)} type={type}
        name={existing?.name ?? newVizName(type)} result={lastResult} onSave={(v) => void saveViz(v)} onCancel={() => setVizDialog(null)} />
    );
  })();

  return (
    <div ref={columnRef} className="flex h-full min-h-0 min-w-0 flex-1 flex-col" onMouseDownCapture={() => ctx.focusGroup(groupId)}>
      {compare && (
        <div className="flex h-11 shrink-0 items-center gap-3 border-b border-[var(--accent-2-line)] bg-[var(--accent-2-bg)] px-3">
          <Badge tone="violet" icon={<History />}>Version from {new Date(compare.created_at).toLocaleString()}</Badge>
          <span className="text-[var(--muted)]">compared with the text in the editor</span>
          <Button size="sm" variant="primary" className="ml-2" onClick={() => { patchTab(tab.id, { statement: compare.statement ?? tab.statement }); ctx.setCompare(null); }} disabled={compare.statement === undefined}>Restore this version</Button>
          <Button size="sm" variant="ghost" className="ml-auto" onClick={() => ctx.setCompare(null)}>Exit comparison</Button>
        </div>
      )}

      <Toolbar compact={compact} tight={tight}
        run={{ label: runLabel, running: run?.status === "running", onRun: () => void execute(), onCancel: cancel, runAll: prefs.runAll, onRunAll: (v) => updatePrefs({ runAll: v }), limit: prefs.limit,
          onLimit: (n) => updatePrefs({ limit: n }), onRunDownload: (kind) => void execute({ limit: 100000, download: kind }) }}
        status={status}
        catalogPicker={{ rows: catalog.schemaRows, catalog: activeCatalog, schema: tab.schema || catalog.defaultSchema, onPick: (c, s) => patchTab(tab.id, { catalog: c, schema: s }) }}
        more={moreItems}
        onGenerate={() => openInline()} generateActive={inline !== null} onAssist={assist} onOpenPanel={() => ctx.setRightView(ctx.rightView === ASSISTANT ? null : ASSISTANT)} panelOpen={ctx.rightView === ASSISTANT}
        computePicker={{ compute: computeOpt, options: compute.options, loaded: compute.loaded, compact, onPick: (k) => patchTab(tab.id, { compute: k, schema: "", catalog: "" }) }}
        onSchedule={() => setScheduleOpen(true)}
        onSave={() => void save()} dirty={dirty} saveTitle="Save (Cmd+S)"
        commentsCount={ctx.commentCounts[tab.queryId] ?? 0} commentsActive={ctx.rightView === "comments"} onComments={toggleComments}
        onShare={() => setShareOpen(true)}
        resultsOpen={prefs.bottomOpen} onToggleResults={toggleResults} />

      <div ref={bodyRef} className="relative flex min-h-0 flex-1 flex-col">
        <div className={cx("relative min-h-0 flex-1", !editorVisible && "hidden")}>
          {compare ? <VersionDiff original={compare.statement ?? ""} modified={tab.statement} /> : (
            <>
              <MonacoEditor path={tab.id} value={tab.statement} onChange={(v) => { if (!writing.current) written.current?.clear(); patchTab(tab.id, { statement: v }); }} onRun={() => void execute()} onSave={() => void save()}
                onGenerate={() => openInline()} onFormat={format} onSelectionChange={setHasSelection} onAssist={assist}
                onMount={(e) => {
                  editorRef.current = e;
                  setContentLeft(e.getLayoutInfo().contentLeft);
                  e.onDidLayoutChange((l) => setContentLeft(l.contentLeft));
                  e.onDidFocusEditorText(() => ctx.focusGroup(groupId));
                }}
                catalog={catalog.context} />
              {inline && (
                <InlineAssist key={inline.nonce} editor={inline.editor} engine={engine} schema={tab.schema} start={inline.start} onClose={() => setInline(null)}
                  tables={() => Object.entries(catalog.tables).flatMap(([schema, ts]) => ts.map((t) => ({ qualified: `${schema}.${t.name}`, columns: [] as string[] })))}
                  lastError={() => { const o = run?.status === "done" ? [...run.outcomes].reverse().find((x) => !x.ok) : undefined; return o && !o.ok ? o.error : null; }} />
              )}
              {tab.statement === "" && (
                <div className="pointer-events-none absolute text-[13px] leading-5 text-[var(--muted)]" style={{ left: contentLeft + 4, top: EDITOR_PADDING_TOP, fontFamily: EDITOR_FONT }}>
                  Start typing SQL, or <button type="button" onClick={() => openInline()} className="pointer-events-auto inline-flex items-center gap-1 text-[var(--accent-2)] hover:underline"><Sparkles size={12} />generate it with {AI_NAME}</button> (Cmd+I)
                </div>
              )}
            </>
          )}
        </div>
        {editorVisible && <ParamBar names={paramNames} params={tab.params} onValue={setParam} onAdd={addParameter} onRename={renameParam} onRemove={removeParam} />}
        {prefs.bottomOpen ? (
          <>
            {editorVisible && (
              <div onMouseDown={startDrag} onKeyDown={resizeByKey} tabIndex={0} role="separator" aria-orientation="horizontal" aria-valuenow={outputH} aria-label="Resize results"
                className="relative h-px shrink-0 cursor-row-resize bg-[var(--divider)] outline-none before:absolute before:inset-x-0 before:-top-1 before:h-2.5 before:content-[''] hover:bg-[var(--accent)] hover:shadow-[0_0_8px_var(--accent)] focus-visible:bg-[var(--accent)]" />
            )}
            <div style={editorVisible ? { height: outputH } : undefined} className={cx("min-h-0 shrink-0 border-t border-[var(--divider)]", !editorVisible && "flex-1")}>
              <ResultsPanel run={run} tabName={tab.name} vizs={tab.vizs} view={tab.view} onView={(v) => patchTab(tab.id, { view: v })}
                onAddViz={() => setVizDialog({ mode: "new", type: "bar" })} onEditViz={(id) => setVizDialog({ mode: "edit", id })}
                onDuplicateViz={(id) => void duplicateViz(id)} onRenameViz={setRenameViz} onDeleteViz={deleteViz}
                onClose={() => { updatePrefs({ bottomOpen: false }); setExpanded(false); }} expanded={expanded} onToggleExpand={() => setExpanded((x) => !x)}
                onOpenHistory={() => ctx.setRightView("history")} onOpenProfile={(sid) => { ctx.setProfileId(sid); ctx.setRightView("profile"); }}
                onDiagnose={() => askAboutError("diagnose")} onFixError={() => askAboutError("fix")} onExplain={openExplain} />
            </div>
          </>
        ) : (
          <button type="button" onClick={() => updatePrefs({ bottomOpen: true })} className="flex h-9 shrink-0 items-center gap-2 border-t border-[var(--divider)] bg-[var(--surface-1)] px-3 font-semibold hover:bg-[var(--hover)]">
            Output<ChevronUp size={16} className="text-[var(--muted)]" />
          </button>
        )}
      </div>

      {shareOpen && <ObjectAccessDialog open kind="query" objectId={tab.queryId} title={tab.name} link={`${window.location.origin}/sql?saved=${tab.queryId}`} onClose={() => setShareOpen(false)} />}
      {scheduleOpen && <ScheduleDialog queryId={tab.queryId} name={tab.name} statement={tab.statement} engine={engine} params={paramsFor(tab.statement, tab.params)} onClose={() => setScheduleOpen(false)} />}
      {startDialog && <StartComputeDialog name={startDialog.opt.name} busy={startDialog.busy} onStart={() => void startAndRun()} onCancel={() => cancelStart()} onOther={() => cancelStart(true)} />}
      {explainTarget && <ExplainDialog target={explainTarget} onClose={() => setExplainTarget(null)} />}
      {vizEditorDialog}
      {renameViz && <RenameVizDialog initialName={tab.vizs.find((v) => v.id === renameViz)?.name ?? ""} onSave={(n) => void renameVizTo(renameViz, n)} onClose={() => setRenameViz(null)} />}
      {confirm && <ConfirmDialog title={confirm.title} action={confirm.action} danger onClose={() => setConfirm(null)} onConfirm={confirm.run}>{confirm.body}</ConfirmDialog>}
    </div>
  );
}
