// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { API } from "@/app/lib";
import { scriptApi } from "@/components/env/envStore";

export type ExperimentType = "agents" | "machine_learning";
export const EXPERIMENT_TYPE_LABEL: Record<ExperimentType, string> = { agents: "Agents", machine_learning: "Machine learning" };

export type Experiment = {
  experiment_id: string; name: string; lifecycle_stage: string; artifact_location: string;
  creation_time: number | null; last_update_time: number | null; tags: Record<string, string>; run_count: number | null;
  type: ExperimentType; description: string; created_by: string | null; owned_by_me: boolean;
};

export type MetricHistory = Record<string, Record<string, MetricPoint[]>>;

export type TraceRow = {
  trace_id: string; name: string | null; state: string; request_time: number; duration_ms: number | null;
  request: string | null; response: string | null; run_id: string | null; user: string | null; session: string | null; tags: Record<string, string>; content_locked?: boolean;
};
export type TracesPage = { items: TraceRow[]; next_page_token: string | null };
export type SpanData = {
  span_id: string; parent_id: string | null; name: string; type: string; status: string; status_message: string | null;
  start_ms: number; end_ms: number | null; inputs: unknown; outputs: unknown; attributes: Record<string, unknown>;
  events: { name: string; time_ms: number; attributes: Record<string, unknown> }[];
};
export type Assessment = { name: string; kind: "feedback" | "expectation"; value: unknown; rationale: string | null; source: string; source_id: string | null; span_id: string | null; created: number | null; error: string | null };
export type TraceDetail = TraceRow & { spans: SpanData[]; assessments: Assessment[]; metadata: Record<string, string> };

export type EvalTable = { path: string; columns: string[]; rows: unknown[][]; truncated: boolean };
export type EvalIndex = { runs: { run_id: string; name: string; tables: string[] }[] };

export type LoggedModelRow = { model_id: string; name: string; created: number | null; run_id: string | null; run_name: string | null; status: string };

type ModelRef = { model_id: string; name: string | null };

export type RunRow = {
  run_id: string; experiment_id: string; name: string; status: string; lifecycle_stage: string;
  start_time: number | null; end_time: number | null; duration_ms: number | null;
  user: string | null; source: string | null; source_type: string | null;
  params: Record<string, string>; metrics: Record<string, number>; tags: Record<string, string>;
  note: string; models: ModelRef[];
};

export type RunDetailData = RunRow & { experiment_name: string; artifact_uri: string; system_tags: Record<string, string> };

export type RunsPage = {
  items: RunRow[]; next_page_token: string | null; param_keys: string[]; metric_keys: string[]; tag_keys: string[];
};

type Hyperparameter = { name: string; default: number | string; label: string };
type Algorithm = { id: string; label: string; hyperparameters: Hyperparameter[] };
export type ServerStatus = { running: boolean; algorithms: Algorithm[] };

export type MetricPoint = { step: number; value: number; timestamp: number };
export type CompareData = { runs: RunRow[]; metric_history: Record<string, Record<string, MetricPoint[]>> };

/** The address MLflow clients use as tracking and registry URI: this workspace's API (with the `/__env/<name>` prefix in an environment other than the default). Every call needs an access token in MLFLOW_TRACKING_TOKEN (Settings > Developer > Access tokens). */
export const trackingUri = scriptApi;

/** The lines that point a Python session at this workspace: the address and the token. */
export function trackingSetup(): string {
  return `import os
import mlflow

os.environ["MLFLOW_TRACKING_TOKEN"] = "<your access token>"  # Settings > Developer > Access tokens
mlflow.set_tracking_uri("${trackingUri()}")`;
}

export const enc = encodeURIComponent;

export function artifactUrl(runId: string, path: string, modelId?: string | null, download = false): string {
  const q = new URLSearchParams({ path });
  if (modelId) q.set("model_id", modelId);
  if (download) q.set("download", "true");
  return `${API}/api/experiments/runs/${enc(runId)}/artifact?${q}`;
}
