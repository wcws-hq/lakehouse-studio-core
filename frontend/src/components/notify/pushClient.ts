// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from "@/app/lib";

export type PushState =
  | { kind: "unsupported"; message: string }
  | { kind: "blocked"; message: string }
  | { kind: "ready"; permission: "default" | "granted" };

const SW_URL = "/sw.js";

/** Decodes the URL-safe base64 server key into the byte array pushManager.subscribe expects. */
export function urlBase64ToUint8Array(key: string): Uint8Array<ArrayBuffer> {
  const padded = (key + "=".repeat((4 - (key.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(padded);
  const out = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

/** What this browser can do right now: unsupported, blocked by the user, or ready to ask or subscribe. */
export function pushState(): PushState {
  if (typeof window === "undefined") return { kind: "unsupported", message: "Browser notifications are not available here." };
  if (!window.isSecureContext) return { kind: "unsupported", message: "Browser notifications need a secure page (HTTPS or localhost)." };
  if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
    return { kind: "unsupported", message: "This browser does not support web push notifications." };
  }
  if (Notification.permission === "denied") {
    return { kind: "blocked", message: "Notifications are blocked for this site. Allow them in your browser's site settings, then reload this page." };
  }
  return { kind: "ready", permission: Notification.permission };
}

/** The push subscription of this browser for the app's service worker, if there is one. */
export async function currentSubscription(): Promise<PushSubscription | null> {
  if (pushState().kind === "unsupported") return null;
  const reg = await navigator.serviceWorker.getRegistration(SW_URL).catch(() => undefined);
  return reg ? reg.pushManager.getSubscription() : null;
}

/** Full opt-in flow: permission, service worker, server key, subscribe, then tell the API. */
export async function enablePush(): Promise<void> {
  const state = pushState();
  if (state.kind !== "ready") throw new Error(state.message);
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    throw new Error(permission === "denied"
      ? "Notifications were blocked. Allow them in your browser's site settings to turn this on."
      : "Notification permission was dismissed. Try again and choose Allow.");
  }
  await navigator.serviceWorker.register(SW_URL);
  const reg = await navigator.serviceWorker.ready;
  const { public_key } = await api<{ public_key: string }>("/api/notifications/push/public-key");
  const key = urlBase64ToUint8Array(public_key);
  let sub = await reg.pushManager.getSubscription();
  const existing = sub?.options.applicationServerKey;
  if (sub && existing && !(existing.byteLength === key.length && new Uint8Array(existing).every((b, i) => b === key[i]))) {
    await sub.unsubscribe();
    sub = null;
  }
  sub ??= await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
  const json = sub.toJSON();
  if (!json.endpoint || !json.keys?.p256dh || !json.keys.auth) throw new Error("The browser returned an incomplete push subscription.");
  await api("/api/notifications/push/subscriptions", {
    method: "POST",
    body: JSON.stringify({ endpoint: json.endpoint, keys: { p256dh: json.keys.p256dh, auth: json.keys.auth }, user_agent: navigator.userAgent }),
  });
}

/** Removes a subscription on the server and, when it is this browser's, in the browser as well. */
export async function removePush(id: number | string, endpoint: string): Promise<void> {
  const mine = await currentSubscription();
  if (mine && mine.endpoint === endpoint) await mine.unsubscribe();
  await api(`/api/notifications/push/subscriptions/${id}`, { method: "DELETE" });
}
