// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import type { BadgeTone } from "@/components/shell";

export type AccessStatus = "pending" | "approved" | "declined" | "invited";

export type AccessHistoryEntry = { at: number; actor: string; action: string; note: string };

export type AccessRequest = {
  id: string;
  name: string;
  email: string;
  company: string;
  role: string;
  team_size: string;
  intent: string;
  status: AccessStatus;
  created_at: number;
  updated_at: number;
  decided_by: { id: string; name: string } | null;
  decided_at: number | null;
  decision_message: string;
  invite_id: string | null;
  invite_status: "pending" | "accepted" | "expired" | "revoked" | null;
  history?: AccessHistoryEntry[];
};

export type AccessCounts = Record<AccessStatus, number>;
export type AccessList = { items: AccessRequest[]; total: number; counts: AccessCounts };

export type ApproveResponse = { request: AccessRequest; invite: { id: string; expires_at: number } | null; link: string | null; emailed: boolean; email_error: string | null };
export type DeclineResponse = { request: AccessRequest; emailed: boolean };
export type BulkItem = { id: string; ok: boolean; status: AccessStatus | null; link: string | null; emailed: boolean; error: string | null };
export type BulkAction = "approve" | "decline";

export const STATUS: Record<AccessStatus, { label: string; tone: BadgeTone }> = {
  pending: { label: "Pending", tone: "info" },
  approved: { label: "Approved", tone: "warn" },
  invited: { label: "Invited", tone: "ok" },
  declined: { label: "Declined", tone: "neutral" },
};

export const SETTINGS_HREF = "/account/settings#access-requests";
export const PUBLIC_FORM_PATH = "/forewarden#request-access";
export const MESSAGE_MAX = 500;

const BASE = "/api/account/access-requests";
const json = (body: unknown) => JSON.stringify(body);

export const accessRequestsApi = {
  list: (status: string, q: string, limit: number, offset: number) => {
    const p = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (status) p.set("status", status);
    if (q) p.set("q", q);
    return api<AccessList>(`${BASE}?${p}`);
  },
  get: (id: string) => api<AccessRequest>(`${BASE}/${encodeURIComponent(id)}`),
  approve: (id: string, message: string) => api<ApproveResponse>(`${BASE}/${encodeURIComponent(id)}/approve`, { method: "POST", body: json({ message }) }),
  decline: (id: string, message: string) => api<DeclineResponse>(`${BASE}/${encodeURIComponent(id)}/decline`, { method: "POST", body: json({ message }) }),
  bulk: (action: BulkAction, ids: string[], message: string) => api<{ results: BulkItem[] }>(`${BASE}/bulk`, { method: "POST", body: json({ action, ids, message }) }),
  remove: (id: string) => api<{ ok: boolean }>(`${BASE}/${encodeURIComponent(id)}`, { method: "DELETE" }),
};

/** Epoch seconds to a readable date and time. */
export function fmtWhen(sec: number | null | undefined): string {
  return sec ? new Date(sec * 1000).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" }) : "-";
}

const CHANGED = "lakehouse:access-requests-changed";

/** Tells the navigation badge to refetch the pending count right away. */
export function notifyAccessRequestsChanged() {
  window.dispatchEvent(new Event(CHANGED));
}

/** Pending requests for the navigation badge: a one-row list call, refreshed every minute and after any decision. `null` until known or when it cannot be read. */
export function usePendingCount(enabled: boolean): number | null {
  const [count, setCount] = useState<number | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const load = () => accessRequestsApi.list("pending", "", 1, 0).then((r) => { if (alive) setCount(r.counts.pending); }, () => { if (alive) setCount(null); });
    void load();
    const id = setInterval(load, 60_000);
    window.addEventListener(CHANGED, load);
    return () => { alive = false; clearInterval(id); window.removeEventListener(CHANGED, load); };
  }, [enabled]);
  return count;
}
