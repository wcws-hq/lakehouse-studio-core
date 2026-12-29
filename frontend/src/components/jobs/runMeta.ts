// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Run } from "./types";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "Oct 14, 2026, 09:15 PM" in the browser's timezone. */
export function fmtStart(ms: number | null | undefined): string {
  if (!ms) return "-";
  const d = new Date(ms);
  const h = d.getHours();
  return `${MONTHS[d.getMonth()]} ${d.getDate()}, ${d.getFullYear()}, ${String(h % 12 || 12).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
}

/** Short machine-readable reason a run did not succeed, derived from how the runner reports the failure. Null for runs that did not fail. */
export function errorCode(run: Pick<Run, "status" | "error">): string | null {
  switch (run.status) {
    case "failed": return run.error?.startsWith("Internal error") ? "InternalError" : "TaskFailed";
    case "cancelled": return "Canceled";
    case "skipped": return "MaxConcurrentRunsExceeded";
    default: return null;
  }
}

/** The job parameters the run used, as `name=value` pairs. */
export function runParameters(run: Pick<Run, "parameters">): string {
  return Object.entries(run.parameters ?? {}).map(([k, v]) => `${k}=${v}`).join(", ");
}
