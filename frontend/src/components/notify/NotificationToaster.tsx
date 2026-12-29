// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect } from "react";
import { API, api } from "@/app/lib";
import { toast } from "@/components/shell/toast";
import { EVENT_ACTION, announceNotificationChange, toastSeverity } from "./format";
import { loadToastPrefs } from "./toastPrefs";
import type { StreamedNotification } from "./types";

const STREAM = `${API}/api/notifications/stream`;
const SILENCE_MS = 45_000; // the server sends a heartbeat every 15 s; three missed ones mean the connection is dead
const BACKOFF_MS = [1000, 2000, 5000, 10_000, 30_000];

/** One notification from the server becomes one toast with a deep link. Pressing it marks the notification read. */
function show(n: StreamedNotification) {
  const open = () => {
    if (n.read_at === null) api(`/api/notifications/${n.id}/read`, { method: "POST", quiet: true }).then(announceNotificationChange, () => undefined);
  };
  const link = n.url && n.url.startsWith("/") ? n.url : undefined;
  toast[toastSeverity(n.kind)](n.title, {
    key: `notification:${n.id}`,
    description: n.body || undefined,
    event: n.event,
    onOpen: open,
    action: link ? { label: n.kind === "test" ? "Open" : EVENT_ACTION[n.event] ?? "Open", href: link } : undefined,
  });
}

/**
 * Subscribes to GET /api/notifications/stream (Server-Sent Events) for as long as the user is signed in and shows every new in-app
 * notification as a toast. The bell stays the history. EventSource reconnects by itself after a network drop and sends Last-Event-ID;
 * when the server answers with an error status it gives up, so those cases reconnect here with a back-off and `last_event_id`.
 */
export default function NotificationToaster() {
  useEffect(() => {
    loadToastPrefs().catch(() => undefined); // a failed load keeps the cached preferences
    let source: EventSource | null = null;
    let retry: number | undefined;
    let failures = 0;
    let lastId: number | null = null;
    let lastSeen = Date.now();
    let stopped = false;
    const seen = new Set<number>();

    const connect = () => {
      source?.close();
      lastSeen = Date.now();
      source = new EventSource(lastId === null ? STREAM : `${STREAM}?last_event_id=${lastId}`);
      source.addEventListener("ready", () => { failures = 0; lastSeen = Date.now(); });
      source.addEventListener("ping", () => { lastSeen = Date.now(); });
      source.addEventListener("notification", (e) => {
        lastSeen = Date.now();
        failures = 0;
        const n = JSON.parse((e as MessageEvent<string>).data) as StreamedNotification;
        lastId = n.id;
        if (seen.has(n.id)) return;
        seen.add(n.id);
        show(n);
        announceNotificationChange();
      });
      source.onerror = () => {
        if (stopped || source?.readyState !== EventSource.CLOSED) return; // CONNECTING: the browser is already retrying
        retry = window.setTimeout(connect, BACKOFF_MS[Math.min(failures++, BACKOFF_MS.length - 1)]);
      };
    };

    const watchdog = window.setInterval(() => {
      if (!stopped && Date.now() - lastSeen > SILENCE_MS) connect();
    }, SILENCE_MS / 3);

    connect();
    return () => {
      stopped = true;
      window.clearInterval(watchdog);
      window.clearTimeout(retry);
      source?.close();
    };
  }, []);

  return null;
}
