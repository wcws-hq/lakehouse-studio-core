// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { FileCode, Folder, Library, History, Info, Keyboard } from "lucide-react";
import { api } from "@/app/lib";
import { AI_NAME } from "@/lib/brand";
import { Dialog, EmptyState, IconButton, cx, toast, type MenuEntry } from "@/components/shell";
import { ItemUnavailable, failureStatus } from "@/components/workspace/privacy";
import { ConfirmDialog } from "@/components/workspace/BrowserDialogs";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import { VyxPanel } from "@/components/ai/vyx/panel";
import type { VyxEditorBridge } from "@/components/ai/vyx/panel/types";
import { FileContextMenu } from "@/components/editor/files/FileContextMenu";
import { fileUrl } from "@/components/editor/files/fileKit";
import { useFileActions } from "@/components/editor/files/useFileActions";
import FilesPanel from "@/components/editor/files/FilesPanel";
import CatalogPanel from "@/components/editor/files/CatalogPanel";
import type { FileItem, FileKind, FileRef } from "@/components/editor/types";
import * as L from "@/components/editor/layoutModel";
import GroupsView, { type GroupHandlers } from "./GroupsView";
import { EditorProvider, type EditorCtx, type FileOp, type PaneApi, type Prefs } from "./EditorContext";
import { CommentsPanel, ExecutionHistoryPanel, InfoPanel, PanelFrame, ProfilePanel, VersionPanel, type RightView } from "./RightPanels";
import { ShortcutsDialog } from "./Dialogs";
import { engineKey, useCompute } from "./useCompute";
import { newQueryName } from "./format";
import { isDirty, snapshot, tabFromQuery } from "./tabState";
import { paramsFor } from "./format";
import type { Catalog } from "./useCatalog";
import type { HistoryItem, QueryVersion, RunState, SavedQuery, StatementOutcome, Viz } from "./types";
import { useAuth } from "@/components/auth/session";
import { userKey } from "@/components/auth/userStorage";

const PREFS_KEY = "lakehouse.sql.prefs";
const RESULTS_KEY = "lakehouse.sql.results";
const DEFAULT_PREFS: Prefs = { limit: 1000, runAll: true, left: "workspace", right: null, bottomOpen: true };
const MAX_PERSISTED_RESULT_CHARS = 300_000;
const ASSISTANT_WIDTH = { normal: 380, wide: 680 };

const RIGHT_VIEWS = ["versions", "info", "comments", "assistant", "profile", "history"];

/** Panel and run preferences from the last visit; a value that is not usable (edited or corrupted storage) falls back to the default. */
function loadPrefs(): Prefs {
  const stored = localStorage.getItem(PREFS_KEY);
  // First visit in a narrow window: the files panel starts closed so the editor keeps its width.
  const base: Prefs = stored === null && window.innerWidth < 1280 ? { ...DEFAULT_PREFS, left: null } : DEFAULT_PREFS;
  try {
    const raw = JSON.parse(stored ?? "{}") as Partial<Prefs>;
    return {
      limit: typeof raw.limit === "number" && Number.isInteger(raw.limit) && raw.limit >= 1 && raw.limit <= 100_000 ? raw.limit : base.limit,
      runAll: typeof raw.runAll === "boolean" ? raw.runAll : base.runAll,
      left: raw.left === null || raw.left === "workspace" || raw.left === "catalog" ? raw.left : base.left,
      right: raw.right === null || RIGHT_VIEWS.includes(raw.right as string) ? (raw.right as Prefs["right"]) : base.right,
      bottomOpen: typeof raw.bottomOpen === "boolean" ? raw.bottomOpen : base.bottomOpen,
    };
  } catch {
    return base;
  }
}

function loadResults(userId: string | null): Record<string, RunState> {
  try {
    const raw = JSON.parse(localStorage.getItem(userKey(RESULTS_KEY, userId)) ?? "{}") as Record<string, StatementOutcome[]>;
    return Object.fromEntries(Object.entries(raw).map(([id, outcomes]) => [id, { status: "done" as const, outcomes }]));
  } catch {
    return {};
  }
}

type Closed = { kind: "query" | "alert"; id: string };

/** Whether a group other than `groupId` still shows the tab, so closing it there loses nothing. */
const shownElsewhere = (s: L.EditorState, groupId: string, id: string) => Object.values(s.groups).some((g) => g.id !== groupId && g.tabIds.includes(id));

/** A rail button of the editor sides: an icon with a glowing bar on the edge of the rail while its panel is open. */
function RailButton({ side, label, icon, active, onClick, className }: { side: "left" | "right"; label: string; icon: React.ReactNode; active: boolean; onClick: () => void; className?: string }) {
  return (
    <span className="relative flex">
      {active && <span aria-hidden className={cx("absolute inset-y-1.5 w-0.5 rounded-full bg-[image:var(--grad-primary)] shadow-[0_0_8px_var(--accent)]", side === "left" ? "-left-1.5" : "-right-1.5")} />}
      <IconButton label={label} icon={icon} active={active} onClick={onClick} className={className} />
    </span>
  );
}

export default function SqlEditor() {
  const router = useRouter();
  const search = useSearchParams().toString();
  const userId = useAuth().status.user?.id ?? null;
  const [ed, setEd] = useState<L.EditorState>(() => L.loadState(userId));
  /** Tabs restored from the previous session; the query list decides which of them still exist (new tabs may be newer than the list). */
  const [restoredIds] = useState(() => new Set(Object.keys(ed.tabs)));
  const [profileId, setProfileId] = useState<string | null>(null);
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs);
  const [runs, setRuns] = useState<Record<string, RunState>>(() => loadResults(userId));
  const [wide, setWide] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [unavailable, setUnavailable] = useState<number | null>(null);
  const [queries, setQueries] = useState<SavedQuery[] | null>(null);
  const [queriesKey, setQueriesKey] = useState(0);
  const [filesKey, setFilesKey] = useState(0);
  const [versionsKey, setVersionsKey] = useState(0);
  const [historyKey, setHistoryKey] = useState(0);
  const [compare, setCompare] = useState<EditorCtx["compare"]>(null);
  const [commentCounts, setCommentCounts] = useState<Record<string, number>>({});
  const [panelCatalog, setPanelCatalog] = useState<Catalog | null>(null);
  const [reveal, setReveal] = useState<{ kind: FileKind; id: string; nonce: number } | null>(null);
  const [tabMenu, setTabMenu] = useState<{ groupId: string; tabId: string; at: { x: number; y: number } } | null>(null);
  const [fileMenu, setFileMenu] = useState<{ item: FileItem; at: { x: number; y: number } } | null>(null);
  const [pendingClose, setPendingClose] = useState<{ groupId: string; tabIds: string[]; message: string } | null>(null);
  const apis = useRef(new Map<string, PaneApi>());
  const closedStack = useRef<Closed[]>([]);
  const handledSearch = useRef<string | null>(null);
  /** Set when a folder was trashed: the next query list closes every tab whose query it no longer has, not only restored ones. */
  const pruneMissing = useRef(false);
  const edRef = useRef(ed);
  useEffect(() => { edRef.current = ed; });

  const compute = useCompute();
  // the profile panel needs a statement id that does not survive a reload
  const rightView = prefs.right === "profile" && profileId === null ? null : prefs.right;
  const setRightView = useCallback((v: RightView | null) => setPrefs((p) => ({ ...p, right: v })), []);
  const tab = L.focusedTab(ed);

  const update = useCallback((fn: (s: L.EditorState) => L.EditorState) => setEd((s) => fn(s)), []);
  const updatePrefs = useCallback((p: Partial<Prefs>) => setPrefs((cur) => ({ ...cur, ...p })), []);

  useEffect(() => { L.saveState(ed, userId); }, [ed, userId]);
  useEffect(() => { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); }, [prefs]);
  useEffect(() => {
    // keep the last results of open tabs so a reload shows them again; big results and rows a data policy masked or filtered are not persisted
    const kept: Record<string, StatementOutcome[]> = {};
    for (const [id, r] of Object.entries(runs)) {
      if (r.status === "done" && ed.tabs[id] && !r.outcomes.some((o) => o.ok && o.result.governed) && JSON.stringify(r.outcomes).length < MAX_PERSISTED_RESULT_CHARS) kept[id] = r.outcomes;
    }
    try { localStorage.setItem(userKey(RESULTS_KEY, userId), JSON.stringify(kept)); } catch { /* storage full: results just are not kept */ }
  }, [runs, ed.tabs, userId]);

  // ---------- saved queries ----------

  useEffect(() => {
    const prune = pruneMissing.current;
    pruneMissing.current = false;
    api<{ items: SavedQuery[] }>("/api/queries").then(({ items }) => {
      setQueries(items);
      // Restored tabs may point at queries renamed, trashed or deleted elsewhere; so may any tab after a folder went to the trash.
      setEd((s) => {
        let next = s;
        for (const t of Object.values(s.tabs)) {
          if (t.kind !== "query") continue;
          const q = items.find((x) => x.id === t.queryId);
          if (q) { if (q.name !== t.name) next = L.patchTab(next, t.id, { name: q.name }); }
          else if (prune || restoredIds.has(t.id)) next = L.closeEverywhere(next, "query", t.queryId);
        }
        return next;
      });
    }).catch((e) => toast.error(e));
  }, [queriesKey, restoredIds]);

  // an alert tab whose alert was trashed or deleted elsewhere closes
  useEffect(() => {
    for (const t of Object.values(edRef.current.tabs)) {
      if (t.kind !== "alert") continue;
      api<{ name: string }>(`/api/alerts/${t.alertId}`)
        .then((a) => setEd((s) => (s.tabs[t.id] && s.tabs[t.id].name !== a.name ? L.patchTab(s, t.id, { name: a.name }) : s)))
        .catch(() => setEd((s) => L.closeEverywhere(s, "alert", t.alertId)));
    }
  }, [queriesKey]);

  const reloadQueries = useCallback(() => setQueriesKey((n) => n + 1), []);

  const loadSaved = useCallback(async (id: string) => {
    const [q, vizs, comp] = await Promise.all([
      api<SavedQuery>(`/api/queries/${id}?open=true`),
      api<Viz[]>(`/api/query-assets/${id}/visualizations`),
      api<{ choice: string | null }>(`/api/query-assets/${id}/compute`),
    ]);
    return tabFromQuery(q, vizs, comp.choice);
  }, []);

  const openQuery = useCallback(async (id: string, groupId?: string) => {
    const existing = L.findTabByRef(edRef.current, "query", id);
    if (existing) { update((s) => L.openTab(s, existing, groupId)); return; }
    try {
      const t = await loadSaved(id);
      update((s) => L.openTab(s, t, groupId));
    } catch (e) {
      const status = failureStatus(e);
      if (status === 403 || status === 404) setUnavailable(status); else toast.error(e);
    }
  }, [loadSaved, update]);

  const openAlert = useCallback(async (id: string, groupId?: string) => {
    const existing = L.findTabByRef(edRef.current, "alert", id);
    if (existing) { update((s) => L.openTab(s, existing, groupId)); return; }
    try {
      const a = await api<{ name: string }>(`/api/alerts/${id}`);
      update((s) => L.openTab(s, { kind: "alert", id: crypto.randomUUID(), alertId: id, name: a.name }, groupId));
    } catch (e) { toast.error(e); }
  }, [update]);

  const revealFile = useCallback((kind: FileKind, id: string) => {
    setPrefs((p) => ({ ...p, left: "workspace" }));
    setReveal({ kind, id, nonce: Date.now() });
  }, []);

  /** Creates a saved query in the caller's home folder (the API default) and opens it in a new tab. */
  const newDraft = useCallback(async (opts?: { statement?: string; groupId?: string; compute?: string | null; schema?: string; showInTree?: boolean }) => {
    try {
      const key = opts?.compute ?? null;
      const engine = key ? (compute.find(key)?.engine ?? (key.startsWith("engine:") ? key.slice(7) : null)) : null;
      const q = await api<SavedQuery>("/api/queries", { method: "POST", body: JSON.stringify({ name: newQueryName(), statement: opts?.statement ?? "", engine, schema_name: opts?.schema || null }) });
      const t = tabFromQuery(q, [], key);
      update((s) => L.openTab(s, t, opts?.groupId));
      reloadQueries();
      setFilesKey((n) => n + 1);
      if (opts?.showInTree !== false) revealFile("query", q.id);
    } catch (e) { toast.error(e); }
  }, [compute, update, reloadQueries, revealFile]);

  // Requests made through the URL: a saved query, an alert, a history statement, SQL from another page, or a new draft.
  useEffect(() => {
    if (search === "") { handledSearch.current = null; return; }
    if (handledSearch.current === search) return;
    handledSearch.current = search;
    const sp = new URLSearchParams(search);
    const saved = sp.get("saved"), alertId = sp.get("alert"), historyId = sp.get("history"), sql = sp.get("query");
    router.replace("/sql");
    void (async () => {
      try {
        if (saved) await openQuery(saved);
        else if (alertId) await openAlert(alertId);
        else if (historyId) {
          const h = await api<HistoryItem>(`/api/history/${historyId}`);
          if (h.statement === null) throw new Error("This statement is encrypted. Only the person who ran it can open it in the editor.");
          await newDraft({ statement: h.statement, compute: engineKey(h.engine), schema: h.schema_name ?? "" });
        } else if (sql !== null || sp.has("new")) await newDraft({ statement: sql ?? "" });
      } catch (e) { toast.error(e); }
    })();
  }, [search, router, openQuery, openAlert, newDraft]);

  // ---------- closing ----------

  const clearRun = (tabId: string) => setRuns((r) => (tabId in r ? Object.fromEntries(Object.entries(r).filter(([k]) => k !== tabId)) : r));

  const closeNow = useCallback((groupId: string, tabIds: string[]) => {
    const s = edRef.current;
    for (const id of tabIds) {
      const t = s.tabs[id];
      if (t && !shownElsewhere(s, groupId, id)) closedStack.current.push(L.refOf(t));
    }
    update((cur) => L.closeMany(cur, groupId, tabIds));
    for (const id of tabIds) if (!shownElsewhere(s, groupId, id)) clearRun(id);
  }, [update]);

  /** Closes tabs in one group; asks once when any of them has unsaved edits and no other group shows it. */
  const closeTabs = useCallback((groupId: string, tabIds: string[]) => {
    const s = edRef.current;
    const losing = tabIds.map((id) => s.tabs[id]).filter((t) => t && isDirty(t) && !shownElsewhere(s, groupId, t.id));
    if (losing.length > 0) {
      setPendingClose({ groupId, tabIds, message: losing.length === 1 ? `"${losing[0].name}" has unsaved changes. Close it anyway?` : `${losing.length} tabs have unsaved changes. Close them anyway?` });
      return;
    }
    closeNow(groupId, tabIds);
  }, [closeNow]);

  const reopenClosed = useCallback(async () => {
    while (closedStack.current.length > 0) {
      const last = closedStack.current.pop()!;
      if (L.findTabByRef(edRef.current, last.kind, last.id)) continue;
      if (last.kind === "query") await openQuery(last.id); else await openAlert(last.id);
      return;
    }
    toast.info("No recently closed tabs");
  }, [openQuery, openAlert]);

  // ---------- file actions (rename, move, trash, clone, favorites) ----------

  const actions = useFileActions({
    onRenamed: (item) => {
      if (item.kind === "query" || item.kind === "alert") update((s) => { const t = L.findTabByRef(s, item.kind as "query" | "alert", item.id); return t ? L.patchTab(s, t.id, { name: item.name }) : s; });
      reloadQueries();
      setFilesKey((n) => n + 1);
    },
    onMoved: () => { reloadQueries(); setFilesKey((n) => n + 1); },
    onTrashed: (item) => {
      if (item.kind === "query" || item.kind === "alert") {
        const t = L.findTabByRef(edRef.current, item.kind, item.id);
        update((s) => L.closeEverywhere(s, item.kind as "query" | "alert", item.id));
        if (t) clearRun(t.id);
      } else if (item.kind === "folder") pruneMissing.current = true; // the queries below it are gone too; the refreshed list says which
      reloadQueries();
      setFilesKey((n) => n + 1);
    },
    onRestored: () => { reloadQueries(); setFilesKey((n) => n + 1); },
    onCloned: (item) => {
      if (item.kind === "query") void openQuery(item.id);
      else if (item.kind === "alert") void openAlert(item.id);
      reloadQueries();
      setFilesKey((n) => n + 1);
      if (item.kind === "query" || item.kind === "alert") revealFile(item.kind, item.id);
    },
    onStarred: () => { reloadQueries(); setFilesKey((n) => n + 1); },
  });

  /** Saves a tab's edits so a copy made from the server (clone) includes what is on screen. */
  async function flushTab(queryId: string) {
    const t = L.findTabByRef(edRef.current, "query", queryId);
    if (!t || t.kind !== "query" || !isDirty(t)) return;
    const key = t.compute ?? compute.defaultKey;
    const engine = compute.find(key)?.engine ?? (key.startsWith("engine:") ? key.slice(7) : null);
    await api(`/api/queries/${queryId}`, { method: "PATCH", body: JSON.stringify({ statement: t.statement, engine, schema_name: t.schema || null, parameters: paramsFor(t.statement, t.params) }) });
    update((s) => L.patchTab(s, t.id, { saved: snapshot({ ...t, compute: key }), compute: key }));
  }

  const tabActions = {
    ...actions,
    clone: (ref: FileRef) => {
      void (ref.kind === "query" ? flushTab(ref.id) : Promise.resolve()).then(() => actions.clone(ref)).catch((e) => toast.error(e));
    },
  };

  function fileOp(op: FileOp, t: { queryId: string }) {
    const ref: FileRef = { kind: "query", id: t.queryId };
    if (op === "clone") tabActions.clone(ref);
    else if (op === "rename") actions.rename(ref);
    else if (op === "trash") actions.trash(ref);
    else if (op === "star") void actions.toggleStar(ref);
    else if (op === "copyId") void actions.copy(ref, "id");
    else revealFile("query", t.queryId);
  }

  async function renameTab(tabId: string, name: string) {
    const t = edRef.current.tabs[tabId];
    const next = name.trim();
    if (!t || !next || next === t.name) return;
    const ref = L.refOf(t);
    try {
      await api(`/api/workspace/items/${ref.kind}/${ref.id}`, { method: "PATCH", body: JSON.stringify({ name: next }) });
      update((s) => L.patchTab(s, tabId, { name: next }));
      reloadQueries();
      setFilesKey((n) => n + 1);
      toast.success(`Renamed to "${next}"`);
    } catch (e) { toast.error(e); }
  }

  // ---------- group handlers ----------

  const handlers: GroupHandlers = {
    select: (g, id) => { update((s) => L.activate(s, g, id)); setCompare(null); },
    close: (g, id) => closeTabs(g, [id]),
    add: (g) => void newDraft({ groupId: g, compute: compute.defaultKey }),
    rename: (id, name) => void renameTab(id, name),
    context: (g, id, at) => setTabMenu({ groupId: g, tabId: id, at }),
    dropTab: (g, tabId, from, before) => update((s) => L.moveTab(s, tabId, from, g, before)),
    dropFile: (g, file) => {
      if (file.kind === "query") void openQuery(file.id, g);
      else if (file.kind === "alert") void openAlert(file.id, g);
      else router.push(fileUrl({ kind: file.kind as FileKind, id: file.id }));
    },
    split: (g, dir) => { const id = edRef.current.groups[g]?.active; if (id) update((s) => L.splitTab(s, g, id, dir)); },
    resize: (path, sizes) => update((s) => ({ ...s, root: L.setSizes(s.root, path, sizes) })),
    focus: (g) => update((s) => L.focusGroup(s, g)),
    alertSaved: (id, name) => { update((s) => L.patchTab(s, id, { name })); setFilesKey((n) => n + 1); },
  };

  // ---------- keyboard ----------

  useEffect(() => {
    let chord = 0;
    const onKey = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      if (!mod) return;
      const s = edRef.current;
      const g = s.groups[s.focused];
      if (e.code === "KeyW" && !e.shiftKey && !e.altKey && g?.active) { e.preventDefault(); closeTabs(g.id, [g.active]); return; }
      if (e.code === "KeyT" && e.shiftKey) { e.preventDefault(); void reopenClosed(); return; }
      if (e.code === "KeyK" && !e.shiftKey && !e.altKey) { chord = Date.now(); return; }
      if (e.code === "Backslash" && Date.now() - chord < 1500 && g?.active) {
        e.preventDefault();
        e.stopPropagation();
        chord = 0;
        update((cur) => L.splitTab(cur, g.id, g.active!, "row"));
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [closeTabs, reopenClosed, update]);

  // ---------- tab context menu ----------

  const menuTab = tabMenu ? ed.tabs[tabMenu.tabId] : null;
  const tabMenuLead: MenuEntry[] = (() => {
    if (!tabMenu || !menuTab) return [];
    const { groupId, tabId } = tabMenu;
    const g = ed.groups[groupId];
    const idx = g.tabIds.indexOf(tabId);
    const others = g.tabIds.filter((id) => id !== tabId);
    const right = g.tabIds.slice(idx + 1);
    const saved = g.tabIds.filter((id) => !isDirty(ed.tabs[id]));
    return [
      { label: "Close", items: [
        { label: "Close", onSelect: () => closeTabs(groupId, [tabId]) },
        { label: "Close others", disabled: others.length === 0, onSelect: () => closeTabs(groupId, others) },
        { label: "Close tabs to the right", disabled: right.length === 0, onSelect: () => closeTabs(groupId, right) },
        { label: "Close all", onSelect: () => closeTabs(groupId, [...g.tabIds]) },
        { label: "Close saved", disabled: saved.length === 0, onSelect: () => closeTabs(groupId, saved) },
      ] },
      { label: "Split", items: [
        { label: "Split right", onSelect: () => update((s) => L.splitTab(s, groupId, tabId, "row")) },
        { label: "Split down", onSelect: () => update((s) => L.splitTab(s, groupId, tabId, "column")) },
        { label: "Move to other group", onSelect: () => update((s) => L.moveToOtherGroup(s, groupId, tabId)) },
      ] },
      { type: "separator" },
      { label: "Reveal in file browser", onSelect: () => { const r = L.refOf(menuTab); revealFile(r.kind, r.id); } },
    ];
  })();

  // ---------- assistant bridge ----------

  const focusedApi = () => apis.current.get(edRef.current.focused) ?? null;
  const focusedCompute = tab?.kind === "query" ? compute.find(tab.compute ?? compute.defaultKey) : null;
  const engine = focusedCompute?.engine ?? (tab?.kind === "query" && tab.compute?.startsWith("engine:") ? tab.compute.slice(7) : "duckdb");
  const bridge: VyxEditorBridge = useMemo(() => ({
    tabId: tab?.id ?? "",
    queryId: tab?.kind === "query" ? tab.queryId : null,
    queryName: tab?.name ?? "",
    engine,
    schema: tab?.kind === "query" ? tab.schema : "",
    limit: prefs.limit,
    getSql: () => { const a = focusedApi(); return a ? (a.getSelected() || a.getFull()) : ""; },
    getFullSql: () => focusedApi()?.getFull() ?? "",
    hasSelection: () => focusedApi()?.hasSelection() ?? false,
    writeSql: (sql, opts) => focusedApi()?.writeSql(sql, opts?.highlight !== false, opts?.target),
    insertSql: (sql) => focusedApi()?.insertText(sql),
    run: async (sql) => {
      const a = focusedApi();
      if (!a) return { ok: false as const, error: "No query editor is open." };
      const outcomes = await a.run(sql, AI_NAME);
      if (!outcomes) return { ok: false as const, error: "The run did not start. Another run may be in progress or the compute choice was cancelled.", notRun: true };
      const failed = outcomes.find((o) => !o.ok);
      if (failed && !failed.ok) return { ok: false as const, error: failed.error, status: failed.status, notRun: failed.skipped === true };
      const withRows = [...outcomes].reverse().find((o) => o.ok && o.result.columns.length > 0);
      const result = (withRows ?? outcomes[outcomes.length - 1]);
      if (!result.ok) return { ok: false as const, error: result.error, status: result.status };
      return {
        ok: true as const, columns: result.result.columns.map((c) => c.name), rows: result.result.rows, rowCount: result.result.row_count,
        truncated: result.result.truncated, durationMs: outcomes.reduce((n, o) => n + (o.ok ? o.result.duration_ms : 0), 0),
      };
    },
    lastResult: () => {
      const r = focusedApi()?.lastResult();
      if (r) return { columns: r.columns.map((c) => c.name), rows: r.rows, rowCount: r.row_count, truncated: r.truncated, error: null };
      const run = edRef.current.focused && tab ? runs[tab.id] : undefined;
      const err = run?.status === "done" ? [...run.outcomes].reverse().find((o) => !o.ok) : undefined;
      return err && !err.ok ? { columns: [], rows: [], rowCount: 0, truncated: false, error: err.error } : null;
    },
    tables: () => (panelCatalog ? Object.entries(panelCatalog.tables).flatMap(([schema, ts]) => ts.map((t) => ({ qualified: `${schema}.${t.name}`, columns: [] as string[] }))) : []),
    queries: () => (queries ?? []).map((q) => ({ id: q.id, name: q.name, statement: q.statement })),
    openQuery: (id) => { void openQuery(id); },
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [tab?.id, tab?.name, tab?.kind === "query" ? tab.schema : "", engine, prefs.limit, panelCatalog, runs, queries]);

  // ---------- context for the groups ----------

  const ctx: EditorCtx = {
    prefs, updatePrefs, runs, setRuns, compute, queries, reloadQueries, rightView, setRightView, compare, setCompare,
    commentCounts,
    bumpHistory: () => setHistoryKey((n) => n + 1), bumpVersions: () => setVersionsKey((n) => n + 1), setProfileId,
    openShortcuts: () => setShortcutsOpen(true),
    patchTab: (id, patch) => update((s) => L.patchTab(s, id, patch)),
    loadSaved, fileOp,
    publishCatalog: setPanelCatalog,
    registerApi: (g, a) => { if (a) apis.current.set(g, a); else apis.current.delete(g); },
    focusGroup: (g) => update((s) => L.focusGroup(s, g)),
  };

  useEffect(() => {
    // comment counts for the focused query
    if (tab?.kind !== "query") return;
    const id = tab.queryId;
    api<unknown[]>(`/api/query-assets/${id}/comments`).then((c) => setCommentCounts((m) => ({ ...m, [id]: c.length }))).catch(() => undefined);
  }, [tab?.kind === "query" ? tab.queryId : null]); // eslint-disable-line react-hooks/exhaustive-deps

  const queryTab = tab?.kind === "query" ? tab : null;
  const savedQuery = queryTab ? (queries?.find((q) => q.id === queryTab.queryId) ?? null) : null;
  const activeFile: FileRef | null = tab ? L.refOf(tab) : null;
  const rightWidth = rightView === "assistant" ? (wide ? ASSISTANT_WIDTH.wide : ASSISTANT_WIDTH.normal) : 300;

  const rightRail = (v: RightView, label: string, icon: React.ReactNode, className?: string) => (
    <RailButton side="right" label={label} icon={icon} active={rightView === v} className={className} onClick={() => setRightView(rightView === v ? null : v)} />
  );
  const noQuery = <PanelFrame title="Query" icon={<FileCode />} onClose={() => setRightView(null)}><EmptyState compact art="list" title="No query selected" description="Select a query tab to use this panel." /></PanelFrame>;

  return (
    <EditorProvider value={ctx}>
      <div className="relative flex h-full min-h-0">
        <div className="flex w-11 shrink-0 flex-col items-center gap-1.5 border-r border-[var(--divider)] bg-[var(--shell)] pt-2" role="toolbar" aria-label="Editor panels" aria-orientation="vertical">
          <RailButton side="left" label="Workspace files" icon={<Folder />} active={prefs.left === "workspace"} onClick={() => updatePrefs({ left: prefs.left === "workspace" ? null : "workspace" })} />
          <RailButton side="left" label="Catalog" icon={<Library />} active={prefs.left === "catalog"} onClick={() => updatePrefs({ left: prefs.left === "catalog" ? null : "catalog" })} />
        </div>

        {prefs.left === "workspace" && (
          <aside aria-label="Workspace files" className="w-[270px] shrink-0 border-r border-[var(--divider)] max-md:absolute max-md:inset-y-0 max-md:left-11 max-md:z-20 max-md:max-w-[calc(100%-5.5rem)] max-md:bg-[var(--panel)]">
            <FilesPanel activeFile={activeFile} reveal={reveal} refreshKey={filesKey} actions={actions}
              onOpen={(item) => { if (item.kind === "alert") void openAlert(item.id); else void openQuery(item.id); }}
              onNewQuery={() => void newDraft({ compute: compute.defaultKey })}
              onClose={() => updatePrefs({ left: null })}
              onItemContext={(item, at) => setFileMenu({ item, at })} />
          </aside>
        )}
        {prefs.left === "catalog" && (
          <aside aria-label="Catalog" className="w-[270px] shrink-0 border-r border-[var(--divider)] max-md:absolute max-md:inset-y-0 max-md:left-11 max-md:z-20 max-md:max-w-[calc(100%-5.5rem)] max-md:bg-[var(--panel)]">
            {panelCatalog
              ? <CatalogPanel catalog={panelCatalog} onInsert={(t) => focusedApi()?.insertText(t)} onClose={() => updatePrefs({ left: null })} />
              : <EmptyState compact art="data" title="No catalog yet" description="Open a query to browse its catalog." />}
          </aside>
        )}

        <div className="min-w-0 flex-1"><GroupsView state={ed} handlers={handlers} /></div>

        {rightView && (
          <div style={{ width: rightWidth }} className="shrink-0 border-l border-[var(--divider)] max-md:absolute max-md:inset-y-0 max-md:right-11 max-md:z-20 max-md:w-[calc(100%-5.5rem)]! max-md:bg-[var(--panel)]">
            {rightView === "versions" && (queryTab ? <VersionPanel queryId={queryTab.queryId} reloadKey={versionsKey} selected={compare?.version.id ?? null} onClose={() => { setRightView(null); setCompare(null); }}
              onSelect={(v) => {
                if (!v) { setCompare(null); return; }
                api<QueryVersion>(`/api/query-assets/${queryTab.queryId}/versions/${v.id}`).then((version) => setCompare({ tabId: queryTab.id, version })).catch((e) => toast.error(e));
              }} /> : noQuery)}
            {rightView === "info" && (queryTab ? <InfoPanel query={savedQuery} computeName={focusedCompute?.name ?? "None"} onClose={() => setRightView(null)} /> : noQuery)}
            {rightView === "comments" && (queryTab ? <CommentsPanel queryId={queryTab.queryId} onClose={() => setRightView(null)} onCount={(n) => setCommentCounts((c) => ({ ...c, [queryTab.queryId]: n }))} /> : noQuery)}
            {rightView === "assistant" && <VyxPanel bridge={bridge} onClose={() => setRightView(null)} expanded={wide} onToggleExpand={() => setWide((w) => !w)} />}
            {rightView === "profile" && <ProfilePanel statementId={profileId} onClose={() => setRightView(null)} />}
            {rightView === "history" && <ExecutionHistoryPanel refreshKey={historyKey} onClose={() => setRightView(null)}
              onOpen={(h) => { if (h.statement !== null) void newDraft({ statement: h.statement, compute: engineKey(h.engine), schema: h.schema_name ?? "" }); }} />}
          </div>
        )}
        <div className="flex w-11 shrink-0 flex-col items-center gap-1.5 border-l border-[var(--divider)] bg-[var(--shell)] pt-2" role="toolbar" aria-label="Right panels" aria-orientation="vertical">
          {rightRail("versions", "Version history", <History />)}
          {rightRail("info", "Info", <Info />)}
          {rightRail("assistant", AI_NAME, <VyxIcon />, "!text-[var(--accent-2)]")}
          <IconButton label="Keyboard shortcuts" icon={<Keyboard />} onClick={() => setShortcutsOpen(true)} className="mb-2 mt-auto" />
        </div>

        {shortcutsOpen && <ShortcutsDialog onClose={() => setShortcutsOpen(false)} />}
        {unavailable !== null && <Dialog title="Saved query" width={560} onClose={() => setUnavailable(null)}><ItemUnavailable status={unavailable} what="query" /></Dialog>}
        {pendingClose && (
          <ConfirmDialog title="Unsaved changes" action="Close anyway" danger onClose={() => setPendingClose(null)} onConfirm={() => closeNow(pendingClose.groupId, pendingClose.tabIds)}>
            {pendingClose.message}
          </ConfirmDialog>
        )}
        {actions.dialogs}
        {tabMenu && menuTab && <FileContextMenu target={L.refOf(menuTab)} at={tabMenu.at} lead={tabMenuLead} actions={tabActions} onClose={() => setTabMenu(null)} />}
        {fileMenu && (
          <FileContextMenu target={{ kind: fileMenu.item.kind, id: fileMenu.item.id }} at={fileMenu.at} actions={actions} onClose={() => setFileMenu(null)}
            lead={fileMenu.item.kind === "query" || fileMenu.item.kind === "alert"
              ? [{ label: "Open", onSelect: () => { const i = fileMenu.item; if (i.kind === "alert") void openAlert(i.id); else void openQuery(i.id); } }]
              : [{ label: "Open", href: fileUrl(fileMenu.item) }]} />
        )}
      </div>
    </EditorProvider>
  );
}
