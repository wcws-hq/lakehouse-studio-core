// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef } from "react";
import { ApiError, api } from "@/app/lib";
import { toast } from "@/components/shell/toast";

/** GET and POST /api/auth/session(/activity). Epoch seconds; `expires_at` is the earlier of the idle and the absolute expiry. */
type SessionInfo = {
  id: string;
  method: string;
  created_at: number;
  now: number;
  idle_expires_at: number;
  absolute_expires_at: number;
  expires_at: number;
  idle_seconds: number;
  absolute_seconds: number;
  warn_seconds: number;
  notices: { id: number; message: string; created_at: number }[];
};

const TICK_MS = 1000;
const HEARTBEAT_MS = 60_000;
const POLL_MS = 60_000;
const WARNING_ID = "session-expiry";

function minutesText(seconds: number): string {
  return seconds <= 60 ? "less than a minute" : `about ${Math.ceil(seconds / 60)} minutes`;
}

/**
 * Keeps the session honest while the app is open. It tells the server the user is active (at most once a minute, only from a visible tab),
 * reads the expiry every minute, warns before the session ends (a toast that stays until the user acts), shows security notices once,
 * and calls `onExpired` when the session is over so the gate can ask the user to sign in again without leaving the page. Renders nothing.
 */
export default function SessionWatcher({ onExpired }: { onExpired: () => void }) {
  const expired = useRef(onExpired);
  useEffect(() => { expired.current = onExpired; });

  useEffect(() => {
    let alive = true;
    let info: SessionInfo | null = null;
    let skewMs = 0; // server clock minus this browser's clock
    let lastBeat = 0;
    let lastRead = Date.now();
    let dirty = false;
    let confirming = false;
    let warnKey = "";
    const shown = new Set<number>();

    function apply(s: SessionInfo) {
      info = s;
      skewMs = s.now * 1000 - Date.now();
      lastRead = Date.now();
      const fresh = (s.notices ?? []).filter((n) => !shown.has(n.id));
      if (fresh.length === 0) return;
      for (const n of fresh) { shown.add(n.id); toast.info(n.message, { key: `notice-${n.id}` }); }
      api("/api/auth/notices/seen", { method: "POST", quiet: true, body: JSON.stringify({ ids: fresh.map((n) => n.id) }) }).catch(() => { /* shown again next time */ });
    }

    function failed(e: unknown) {
      if (e instanceof ApiError && e.status === 401) expired.current(); // anything else (offline, a restart) is not the end of the session
    }

    async function readSession(): Promise<SessionInfo | null> {
      try {
        const s = await api<SessionInfo>("/api/auth/session", { quiet: true });
        if (alive) apply(s);
        return s;
      } catch (e) {
        if (alive) failed(e);
        return null;
      }
    }

    async function sendActivity() {
      try {
        const s = await api<SessionInfo>("/api/auth/session/activity", { method: "POST", quiet: true });
        if (alive) apply(s);
      } catch (e) {
        if (alive) failed(e);
      }
    }

    async function confirmEnd() {
      if (confirming) return;
      confirming = true;
      const s = await readSession();
      confirming = false;
      if (alive && s && s.expires_at * 1000 - (Date.now() + skewMs) <= 0) expired.current();
    }

    function tick() {
      const now = Date.now();
      if (dirty && !document.hidden && now - lastBeat >= HEARTBEAT_MS) {
        dirty = false;
        lastBeat = now;
        void sendActivity();
      } else if (now - lastRead >= POLL_MS) {
        lastRead = now;
        void readSession();
      }
      if (!info) return;

      const remaining = info.expires_at - (now + skewMs) / 1000;
      if (remaining <= 0) {
        if (warnKey) { toast.dismiss(WARNING_ID); warnKey = ""; }
        void confirmEnd();
        return;
      }
      if (remaining > info.warn_seconds) {
        if (warnKey) { toast.dismiss(WARNING_ID); warnKey = ""; }
        return;
      }
      const absolute = info.absolute_expires_at <= info.idle_expires_at;
      const key = `${absolute}:${minutesText(remaining)}`;
      if (key === warnKey) return;
      warnKey = key;
      toast.warning("Your session is about to expire", {
        id: WARNING_ID,
        duration: Infinity,
        native: false,
        description: absolute
          ? `For security, a session can only last so long. You will be signed out in ${minutesText(remaining)}. Save your work, then sign in again to continue.`
          : `You will be signed out in ${minutesText(remaining)} because of inactivity.`,
        action: absolute ? undefined : { label: "Stay signed in", onClick: () => { warnKey = ""; void sendActivity(); } },
      });
    }

    const touch = () => { dirty = true; };
    const woke = () => { if (!document.hidden) lastRead = 0; };
    const events = ["pointerdown", "keydown", "scroll", "touchstart"] as const;
    for (const name of events) window.addEventListener(name, touch, { capture: true, passive: true });
    document.addEventListener("visibilitychange", woke);
    void readSession();
    const timer = window.setInterval(tick, TICK_MS);

    return () => {
      alive = false;
      window.clearInterval(timer);
      for (const name of events) window.removeEventListener(name, touch, { capture: true });
      document.removeEventListener("visibilitychange", woke);
      toast.dismiss(WARNING_ID);
    };
  }, []);

  return null;
}
