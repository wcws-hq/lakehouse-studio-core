// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type EvalSetSummary = {
  id: string; name: string; description: string; row_count: number; created_at: string; updated_at: string; last_run_at: string | null;
};
export type EvalRow = { id: string; input: string; expected: string | null; rubric: string | null };
export type EvalSet = { id: string; name: string; description: string; rows: EvalRow[]; created_at: string; updated_at: string };

export type RunStatus = "running" | "done" | "error" | "stopped";
type RunSummary = { mean_score: number | null; pass_rate: number | null; avg_latency_ms: number | null; input_tokens: number; output_tokens: number };
export type EvalRun = {
  id: string; name: string; set_id: string; set_name: string; target: { kind: "agent" | "model"; name: string };
  judge_model: string | null; status: RunStatus; error: string | null; progress: { done: number; total: number };
  summary: RunSummary; mlflow: { experiment_id: string | null; run_id: string | null }; created_by: string; started_at: string; finished_at: string | null;
};
export type EvalResult = {
  row_id: string; input: string; expected: string | null; rubric: string | null; output: string | null; score: number | null; passed: boolean | null;
  rationale: string | null; latency_ms: number | null; input_tokens: number; output_tokens: number; trace_id: string | null; error: string | null;
};
export type RunDetailData = { run: EvalRun; results: EvalResult[] };

export type CompareCell = { output: string | null; score: number | null; passed: boolean | null; rationale: string | null; error: string | null };
export type CompareData = {
  runs: EvalRun[];
  rows: { row_id: string; input: string; expected: string | null; results: Record<string, CompareCell | null> }[];
};

/** `GET /api/agents/status`: chat readiness and the gateway chat models agents and judges can use. */
export type AgentsStatus = {
  chat_ready: boolean; default_model: string | null; models: { alias: string; provider: string; tools: boolean }[]; setup: string[];
};

export const tracesHref = (experimentId: string) => `/experiments/${encodeURIComponent(experimentId)}?tab=traces`;
export const evaluationHref = (experimentId: string) => `/experiments/${encodeURIComponent(experimentId)}?tab=evaluation`;
export const EVALS_HOME = "/ai-gateway?tab=evals";
