// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Decides which finished API calls become breadcrumbs. The last 50 steps are the evidence in an error report, and background polling (the unread count, the toast
 * preferences, the session check, a progress poll) would push the person's own steps out of that window within minutes. A successful GET of a route that already left
 * a breadcrumb within the last five minutes is therefore not recorded again; the first call of a poll stays, so the report still shows that it runs. Anything that is
 * not a plain successful GET (a mutation, a failure, a call that never got an answer) is always recorded. Pure TypeScript with no imports (run by scripts/test-diagnostics.mjs under plain Node).
 */

const REPEAT_WINDOW_MS = 5 * 60_000;
const MAX_ROUTES = 200;

export type PollFilter = (method: string, route: string, status: number, now: number) => boolean;

/** A filter with its own memory: returns true when the call should be recorded as a breadcrumb. */
export function createPollFilter(windowMs: number = REPEAT_WINDOW_MS): PollFilter {
  const lastSeen = new Map<string, number>();
  return (method, route, status, now) => {
    if (method.toUpperCase() !== "GET" || status === 0 || status >= 400) return true;
    const before = lastSeen.get(route);
    if (before !== undefined && now - before < windowMs) return false;
    if (lastSeen.size >= MAX_ROUTES) {
      for (const [key, at] of lastSeen) if (now - at >= windowMs) lastSeen.delete(key);
      if (lastSeen.size >= MAX_ROUTES) lastSeen.clear();
    }
    lastSeen.set(route, now);
    return true;
  };
}
