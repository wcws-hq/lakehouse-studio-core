// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { NotebookCell } from "@/components/workspace/types";
import { resolveCell } from "@/components/workspace/notebook/lang";
import type { ContextCell } from "./api";

const CELLS_BEFORE = 8;
const CELLS_AFTER = 3;
const CODE_CHARS = 4000;
const TEXT_CHARS = 1000;

/** The cells around cell `at` that the model should know about: code the cell probably builds on, and the cells right after it. Empty cells are left out. */
export function contextCells(cells: NotebookCell[], at: number): ContextCell[] {
  const out: ContextCell[] = [];
  for (let i = Math.max(0, at - CELLS_BEFORE); i <= Math.min(cells.length - 1, at + CELLS_AFTER); i++) {
    if (i === at) continue;
    const { language, code } = resolveCell(cells[i]);
    if (!code.trim()) continue;
    const limit = language === "markdown" ? TEXT_CHARS : CODE_CHARS;
    out.push({ index: i, language, code: code.length > limit ? `${code.slice(0, limit)}\n... (cut)` : code });
  }
  return out;
}
