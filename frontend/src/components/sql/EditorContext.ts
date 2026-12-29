// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext, type Dispatch, type SetStateAction } from "react";
import type { QueryTab } from "@/components/editor/layoutModel";
import type { Catalog } from "./useCatalog";
import type { RightView } from "./RightPanels";
import type { Compute } from "./useCompute";
import type { ExecResult, QueryVersion, RunState, SavedQuery, StatementOutcome } from "./types";

type LeftView = "workspace" | "catalog";
export type Prefs = { limit: number; runAll: boolean; left: LeftView | null; right: RightView | null; bottomOpen: boolean };

/** What an editor group needs from the shell (tabs live there, so do the panels beside the groups). */
export type PaneApi = {
  getSelected(): string;
  hasSelection(): boolean;
  getFull(): string;
  /** Replaces the whole editor text, or only the first occurrence of `target`. */
  writeSql(sql: string, highlight: boolean, target?: string): void;
  insertText(text: string): void;
  run(sql?: string, source?: string): Promise<StatementOutcome[] | null>;
  lastResult(): ExecResult | null;
};

export type FileOp = "clone" | "rename" | "trash" | "star" | "copyId" | "reveal";

export type EditorCtx = {
  prefs: Prefs;
  updatePrefs: (p: Partial<Prefs>) => void;
  runs: Record<string, RunState>;
  setRuns: Dispatch<SetStateAction<Record<string, RunState>>>;
  compute: Compute;
  queries: SavedQuery[] | null;
  reloadQueries: () => void;
  rightView: RightView | null;
  setRightView: (v: RightView | null) => void;
  compare: { tabId: string; version: QueryVersion } | null;
  setCompare: (c: { tabId: string; version: QueryVersion } | null) => void;
  commentCounts: Record<string, number>;
  bumpHistory: () => void;
  bumpVersions: () => void;
  setProfileId: (id: string | null) => void;
  openShortcuts: () => void;
  patchTab: (id: string, patch: Partial<QueryTab>) => void;
  loadSaved: (queryId: string) => Promise<QueryTab>;
  fileOp: (op: FileOp, tab: QueryTab) => void;
  /** Called by the focused group so the catalog panel shows what that group's engine reports. */
  publishCatalog: (c: Catalog) => void;
  registerApi: (groupId: string, api: PaneApi | null) => void;
  focusGroup: (groupId: string) => void;
};

const Ctx = createContext<EditorCtx | null>(null);
export const EditorProvider = Ctx.Provider;

export function useEditorCtx(): EditorCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("useEditorCtx outside EditorProvider");
  return c;
}
