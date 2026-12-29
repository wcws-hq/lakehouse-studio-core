// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { PanelRequest } from "./types";

/**
 * Requests the editor makes of the panel (Explain from the context menu, Diagnose error under a failed result).
 * The panel may be closed when one arrives, so the request waits here until a panel takes it. One that nobody took
 * within STALE_MS (no model configured, the panel stayed closed) is dropped instead of firing much later.
 */
const STALE_MS = 15_000;
let pending: { request: PanelRequest; at: number } | null = null;
let counter = 0;
const listeners = new Set<() => void>();

export function postPanelRequest(r: Omit<PanelRequest, "id">) {
  counter += 1;
  pending = { request: { ...r, id: counter }, at: Date.now() };
  listeners.forEach((l) => l());
}

export function takePanelRequest(): PanelRequest | null {
  const p = pending;
  pending = null;
  return p && Date.now() - p.at < STALE_MS ? p.request : null;
}

/** Calls `fn` whenever a request is posted. Returns the unsubscribe function. */
export function onPanelRequest(fn: () => void): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}
