// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { BadgeTone } from "@/components/shell";

export const WEBHOOKS_API = "/api/outbound-webhooks";

export interface EventInfo { name: string; label: string; description: string; group: string }

export interface Subscription {
  id: string;
  name: string;
  url: string;
  host: string;
  enabled: boolean;
  events: string[];
  description: string | null;
  max_attempts: number;
  secret_hint: string;
  created_by: string;
  created_at: string;
  updated_at: string;
  last_status: "succeeded" | "failed" | null;
  last_status_code: number | null;
  last_error: string | null;
  last_attempt_at: string | null;
  last_success_at: string | null;
  queued: number;
  dead: number;
}

export type DeliveryStatus = "pending" | "retrying" | "succeeded" | "dead" | "failed";

export interface Delivery {
  id: string;
  subscription_id: string;
  subscription_name: string;
  event: string;
  event_id: string;
  status: DeliveryStatus;
  attempts: number;
  next_attempt_at: string | null;
  created_at: string;
  updated_at: string;
  last_status_code: number | null;
  last_error: string | null;
  last_duration_ms: number | null;
  test: boolean;
}

export interface Attempt {
  n: number;
  started_at: string;
  duration_ms: number;
  status_code: number | null;
  error: string | null;
  response: string | null;
  request_headers: Record<string, string>;
}

export interface DeliveryDetail extends Delivery {
  payload: unknown;
  payload_raw: string;
  attempt_log: Attempt[];
}

/** Day, month and time without the year or seconds, for table cells that have little room. */
export function fmtShort(iso: string | null | undefined): string {
  if (!iso) return "-";
  return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

export const STATUS_LABEL: Record<DeliveryStatus, string> = {
  pending: "Queued", retrying: "Retrying", succeeded: "Delivered", dead: "Dead letter", failed: "Test failed",
};
export const STATUS_TONE: Record<DeliveryStatus, BadgeTone> = {
  pending: "info", retrying: "warn", succeeded: "ok", dead: "err", failed: "err",
};

/** Receiver sample shown in the subscription drawer; mirrors the README. */
export const VERIFY_SAMPLE = `import hashlib, hmac, time

def verify(secret: str, headers: dict, raw_body: bytes, tolerance: int = 300) -> bool:
    timestamp = headers["X-Lakehouse-Timestamp"]
    if abs(time.time() - int(timestamp)) > tolerance:
        return False  # stale or replayed
    signed = timestamp.encode() + b"." + raw_body
    expected = "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, headers["X-Lakehouse-Signature"])`;
