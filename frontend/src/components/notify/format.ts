// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Window event the settings page fires after it creates notifications, so the bell refreshes at once. */
export const NOTIFY_CHANGED = "ls:notifications-changed";

export const announceNotificationChange = () => window.dispatchEvent(new Event(NOTIFY_CHANGED));

export const CHANNEL_SHORT: Record<string, string> = { in_app: "In-app", email: "Email", webhook: "Destinations", push: "Browser push" };

export function relativeTime(ms: number, now = Date.now()): string {
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 45) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} h ago`;
  const d = Math.round(h / 24);
  if (d < 30) return `${d} d ago`;
  return new Date(ms).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

export const fullTime = (ms: number | null | undefined) =>
  ms ? new Date(ms).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" }) : "-";

/** Label of the toast button that opens what an event is about. */
export const EVENT_ACTION: Record<string, string> = {
  "job.failed": "View run",
  "job.succeeded": "View run",
  "alert.triggered": "View alert",
  "dashboard.published": "Open dashboard",
  "dashboard.refreshed": "Open dashboard",
  "model_endpoint.error": "View endpoint",
  "git.push": "Open",
  "ingestion.finished": "View pipeline",
  "ingestion.retrying": "View pipeline",
  "dbt.finished": "Open dbt",
  "index.finished": "View index",
  "graph.refreshed": "Open graph",
  "serverless.started": "View pool",
};

/** Toast severity for a notification kind from the server (success, info, warning, failure, test). */
export function toastSeverity(kind: string | null | undefined): "success" | "info" | "warning" | "error" {
  if (kind === "failure") return "error";
  if (kind === "warning" || kind === "success") return kind;
  return "info";
}
