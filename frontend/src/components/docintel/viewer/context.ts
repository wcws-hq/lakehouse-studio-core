// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext } from "react";
import type { DocumentRow, FieldResult, ParsedDocument, RunRecord } from "../types";
import type { Selection } from "./model";

/** What the tabs of the right pane read from the viewer: the document, the run being shown, the selection and the ways to change it. */
export type ViewerCtx = {
  documentId: string;
  projectId: string;
  mode: "page" | "inline";
  record: DocumentRow;
  parsed: ParsedDocument;
  /** The run being shown, or null for a document nothing was run on yet. */
  run: RunRecord | null;
  runLoading: boolean;
  runError: string | null;
  runs: RunRecord[];
  reloadRun: () => void;
  openRun: (id: string) => void;
  fields: Record<string, FieldResult>;
  /** Values corrected in this session (saved here or handed in by the review screen), by field name. */
  edits: Record<string, unknown>;
  selection: Selection | null;
  selectField: (name: string | null, item?: number | null, cite?: number | null) => void;
  selectBlock: (id: string) => void;
  selectTable: (index: number, cell?: number | null) => void;
  /** Selects one box by its id (the evidence of a label). */
  selectBox: (id: string) => void;
  /** Page being shown on the canvas. */
  page: number;
  goToPage: (page: number) => void;
  /** The person may record corrections. */
  canCorrect: boolean;
  /** Reports a corrected field value: to the review screen when it listens, else to the API. */
  correctField: (field: string, value: unknown) => Promise<void>;
  /** Labels are corrected here (not by a review screen that owns them). */
  canCorrectLabels: boolean;
  /** Changes with every press of E: the Fields tab starts editing the selected field. */
  editRequest: number;
  /** Re-run and re-parse dialogs; only in page mode. */
  openRerun: (() => void) | null;
  openReparse: (() => void) | null;
};

export const ViewerContext = createContext<ViewerCtx | null>(null);

export function useViewer(): ViewerCtx {
  const c = useContext(ViewerContext);
  if (!c) throw new Error("useViewer needs DocumentViewer above it");
  return c;
}
