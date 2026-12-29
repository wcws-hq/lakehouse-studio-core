// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from "@/app/lib";
import { normalizePrefs, setToastPrefs, type ToastPrefs } from "@/components/shell/toast";

/** Pulls the signed-in user's saved toast preferences from the server. An empty answer means nothing was saved yet. */
export async function loadToastPrefs(): Promise<void> {
  const saved = await api<Record<string, unknown>>("/api/notifications/toast-prefs");
  if (Object.keys(saved).length > 0) setToastPrefs(normalizePrefs(saved));
}

/** Saves the preferences with the user so they follow them to other browsers, and applies them here at once. */
export async function saveToastPrefs(next: ToastPrefs): Promise<void> {
  const saved = await api<ToastPrefs>("/api/notifications/toast-prefs", { method: "PUT", body: JSON.stringify(next) });
  setToastPrefs(normalizePrefs(saved));
}
