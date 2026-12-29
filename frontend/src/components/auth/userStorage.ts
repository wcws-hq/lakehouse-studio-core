// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Browser storage that belongs to one signed-in user. Query results and editor text are stored under `userKey(...)`, so another account in the same
 * browser profile never reads them, and the gate wipes every `lakehouse.*` entry on sign-out and when it sees a different user than the last one.
 */
const PREFIX = "lakehouse.";
const OWNER_KEY = "ls-session-user";
/** Events the diagnostics transport has not delivered yet. They belong to the user who produced them, so they go with the user's other data. */
export const DIAG_QUEUE_KEY = "ls-diag-queue";

/** `lakehouse.sql.results` becomes `lakehouse.sql.results.<user id>`; without a user (auth disabled) the suffix is `local`. */
export function userKey(base: string, userId: string | null): string {
  return `${base}.${userId ?? "local"}`;
}

/** Removes every `lakehouse.*` entry, the owner marker and the undelivered diagnostics events. Theme and density (`ls-*`) are not user data and stay. */
export function clearUserStorage(): void {
  try {
    for (const key of Object.keys(localStorage)) if (key.startsWith(PREFIX)) localStorage.removeItem(key);
    localStorage.removeItem(OWNER_KEY);
    localStorage.removeItem(DIAG_QUEUE_KEY);
  } catch { /* storage unavailable: nothing was kept */ }
}

/** Records who owns this browser's stored data, wiping what the previous user left behind (for example after a session expired and someone else signed in). */
export function adoptUser(userId: string): void {
  try {
    const previous = localStorage.getItem(OWNER_KEY);
    if (previous !== null && previous !== userId) clearUserStorage();
    localStorage.setItem(OWNER_KEY, userId);
  } catch { /* storage unavailable: nothing was kept */ }
}
