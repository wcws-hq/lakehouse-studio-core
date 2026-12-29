// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type EndpointStatus = "ready" | "starting" | "stopped" | "failed" | "scaled_to_zero";

export type Endpoint = {
  name: string; model_name: string; ref_type: "version" | "alias"; ref: string; port: number; desired_state: string; description: string | null;
  created_by: string; created_at: number; updated_at: number; status: EndpointStatus; error: string | null;
  tags: Record<string, string>; workers: number; scale_to_zero: boolean; idle_minutes: number; task: string | null;
  resolved_version: string | null; model_uri: string; invocations_path: string; last_request_at: number | null;
  requests_24h: number; errors_24h: number; p50_ms: number | null; p99_ms: number | null;
  /** Whether the running model server is confined by the execution sandbox (null while it is not running), and who last started it (automatic starts run on their authority). */
  sandboxed?: boolean | null; started_by?: string | null;
  usage?: { cpu_percent: number; memory_mb: number } | null;
  /** Only on the single-endpoint answer: what the signed-in person may do with it. */
  access?: { can_query: boolean };
};

export const ENDPOINT_NAME_RE = /^[a-z0-9][a-z0-9_-]{1,62}$/;
export const RESERVED_NAMES = ["new"];


export type Metrics = {
  count: number; errors: number; avg_ms: number | null; p50_ms: number | null; p90_ms: number | null; p99_ms: number | null; max_ms: number | null;
  window_seconds: number; bucket_seconds: number;
  buckets: { ts: number; count: number; qpm: number; errors_4xx: number; errors_5xx: number; p50_ms: number | null; p90_ms: number | null; p99_ms: number | null; avg_request_bytes: number | null; avg_response_bytes: number | null }[];
};

export type RequestLog = {
  id: number; ts: number; latency_ms: number; status: number; request_bytes: number; response_bytes: number;
  requester: string | null; request_preview: string | null; response_preview: string | null; error: string | null;
};

/** The parts of the registry responses (`/api/models`, `/api/models/{name}`) the endpoint form needs. */
export type RegisteredModel = { name: string; latest_version: string | null; version_count: number };
export type RegisteredModelDetail = { name: string; latest_version: string | null; aliases: Record<string, string>; versions: { version: string; aliases: string[]; stage: string }[] };
