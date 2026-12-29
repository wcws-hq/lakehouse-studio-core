// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "@/app/lib";
import { toast } from "@/components/shell";
import { failureStatus } from "@/components/workspace/privacy";
import { errorMessage } from "@/components/workspace/ui";
import { useAutosave } from "@/components/workspace/useAutosave";
import { normalizeDefinition } from "./normalize";
import type { DashboardFull, DashboardSummary, Definition } from "./types";

const MAX_HISTORY = 100;

/**
 * Loads a dashboard and owns its definition. In edit mode changes are undoable (Cmd/Ctrl+Z) and autosaved to the draft.
 * `mutate` with the same `coalesce` key inside 800 ms replaces the previous history entry (typing in a field).
 * Every save and publish names the draft revision this editor last saw: when someone else saved since, the server answers 409,
 * nothing is overwritten, and `conflict` holds the message until the editor chooses `resolveConflict("theirs" | "mine")`.
 */
export function useDashboardDoc(id: string, mode: "edit" | "view") {
  const edit = mode === "edit";
  const [dash, setDash] = useState<DashboardFull | null>(null);
  const [def, setDef] = useState<Definition | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadStatus, setLoadStatus] = useState<number | null>(null);
  const [hist, setHist] = useState({ undo: 0, redo: 0 });
  const [conflict, setConflict] = useState<string | null>(null);
  const defRef = useRef<Definition | null>(null);
  const revRef = useRef<number | null>(null);
  const failure = useRef<"conflict" | "error" | null>(null);
  const past = useRef<Definition[]>([]);
  const future = useRef<Definition[]>([]);
  const lastCoalesce = useRef<{ key: string; at: number } | null>(null);

  const autosave = useAutosave(async () => {
    if (!defRef.current) return;
    try {
      const saved = await api<{ draft_rev: number }>(`/api/dashboards/${id}/draft`, { method: "PUT", body: JSON.stringify({ draft: defRef.current, base_rev: revRef.current }), quiet: true });
      revRef.current = saved.draft_rev;
      failure.current = null;
    } catch (e) {
      const clash = e instanceof ApiError && e.status === 409;
      failure.current = clash ? "conflict" : "error";
      if (clash) setConflict(errorMessage(e));
      throw e;
    }
  });
  const { touch, flush, discard } = autosave;
  /** Saves what is pending and says how that went: "saved" when the draft on the server now matches the screen. Publishing must not go ahead on anything else. */
  const settle = useCallback(async (): Promise<"saved" | "conflict" | "error"> => { await flush(); return failure.current ?? "saved"; }, [flush]);

  useEffect(() => {
    let live = true;
    api<DashboardFull>(`/api/dashboards/${id}`).then((d) => {
      if (!live) return;
      const initial = d.draft && edit ? normalizeDefinition(d.draft) : d.published_definition ? normalizeDefinition(d.published_definition) : null;
      defRef.current = initial;
      revRef.current = d.draft_rev;
      past.current = [];
      future.current = [];
      setDash(d);
      setDef(initial);
    }).catch((e) => { if (live) { setLoadError(errorMessage(e)); setLoadStatus(failureStatus(e)); } });
    return () => { live = false; };
  }, [id, edit]);

  const commit = useCallback((next: Definition) => {
    defRef.current = next;
    setDef(next);
    setHist({ undo: past.current.length, redo: future.current.length });
    touch();
  }, [touch]);

  const mutate = useCallback((fn: (d: Definition) => Definition, coalesce?: string) => {
    const cur = defRef.current;
    if (!cur) return;
    const next = fn(cur);
    if (next === cur) return;
    const now = Date.now();
    const same = coalesce !== undefined && lastCoalesce.current?.key === coalesce && now - lastCoalesce.current.at < 800;
    if (!same) {
      past.current.push(cur);
      if (past.current.length > MAX_HISTORY) past.current.shift();
    }
    lastCoalesce.current = coalesce !== undefined ? { key: coalesce, at: now } : null;
    future.current = [];
    commit(next);
  }, [commit]);

  const undo = useCallback(() => {
    const prev = past.current.pop();
    if (!prev || !defRef.current) return;
    future.current.push(defRef.current);
    lastCoalesce.current = null;
    commit(prev);
  }, [commit]);

  const redo = useCallback(() => {
    const next = future.current.pop();
    if (!next || !defRef.current) return;
    past.current.push(defRef.current);
    lastCoalesce.current = null;
    commit(next);
  }, [commit]);

  const patchDash = useCallback((patch: Partial<DashboardFull> | DashboardSummary) => setDash((d) => (d ? { ...d, ...patch } : d)), []);

  /** The server refused a write because the draft changed under this editor: the same choice as a refused autosave. */
  const reportConflict = useCallback((message: string) => setConflict(message), []);

  const resolveConflict = useCallback(async (keep: "theirs" | "mine") => {
    try {
      const d = await api<DashboardFull>(`/api/dashboards/${id}`);
      revRef.current = d.draft_rev;
      if (keep === "theirs") {
        const theirs = normalizeDefinition(d.draft);
        defRef.current = theirs;
        past.current = [];
        future.current = [];
        setHist({ undo: 0, redo: 0 });
        setDef(theirs);
        setDash(d);
        discard();
      } else {
        touch();
      }
      setConflict(null);
    } catch (e) { toast.error(e); }
  }, [id, discard, touch]);

  return { dash, def, loadError, loadStatus, mutate, undo, redo, canUndo: hist.undo > 0, canRedo: hist.redo > 0, autosave, settle, patchDash, setDash, defRef, revRef, conflict, reportConflict, resolveConflict };
}
