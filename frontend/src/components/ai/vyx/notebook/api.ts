// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { streamSse } from "../../sse";

/** What the cell assistant asks of POST /api/vyx/editor/turn. "sql" is the write-code mode (free text prompts, both languages). */
export type AssistMode = "sql" | "fix" | "explain" | "optimize" | "comment" | "diagnose";

export type CellLang = "sql" | "python";

/** One neighbouring cell given to the model as context. */
export type ContextCell = { index: number; language: "sql" | "python" | "markdown"; code: string };

export type CellTurnBody = {
  mode: AssistMode;
  message: string;
  engine: string;
  language: CellLang;
  current_sql: string;
  cell: { index: number; language: CellLang };
  context_cells: ContextCell[];
  last_result: { error: string } | null;
  history: { role: "user" | "assistant"; content: string }[];
  attempts: { sql: string; error: string }[];
  model: string | null;
};

export type CellTurnFinal = {
  type: "final";
  text: string;
  /** SQL cells put their code here, python cells in `code`. */
  sql: string | null;
  code?: string | null;
  explanation: string;
  reason: string | null;
  valid: boolean;
  validation_error: string | null;
  refused: boolean;
  refusal: string | null;
  model: string;
};

export type CellTurnEvent =
  | { type: "token"; text: string }
  | { type: "status"; message: string }
  | CellTurnFinal
  | { type: "error"; status: number; message: string; setup: boolean };

export function streamCellTurn(body: CellTurnBody, onEvent: (e: CellTurnEvent) => void, signal: AbortSignal) {
  return streamSse<CellTurnEvent>("/api/vyx/editor/turn", body, onEvent, signal);
}

export const KEY_MODEL = "lakehouse.vyx.notebook.model";
