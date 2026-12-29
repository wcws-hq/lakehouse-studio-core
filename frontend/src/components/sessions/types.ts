// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { relativeTime } from "@/components/notify/format";

export type SessionRow = {
  id: string;
  current: boolean;
  device: { label: string; browser: string; os: string };
  ip: string;
  method: string;
  created_at: number | string;
  last_active_at: number | string;
  expires_at: number | string;
};

export type TrustedDevice = { id: string; label: string; created_at: number | string; expires_at: number | string; last_used_at: number | string | null; current: boolean };

export type RecentSignIn = { at: number | string; label: string; ip: string; method: string; outcome: string };

export type SessionsView = { items: SessionRow[]; trusted_devices: TrustedDevice[]; recent_signins: RecentSignIn[] };

/** Epoch milliseconds of a server time that is either epoch seconds or an ISO string. */
export function toMs(v: number | string | null | undefined): number | null {
  if (v === null || v === undefined || v === "") return null;
  if (typeof v === "number") return v < 1e12 ? v * 1000 : v;
  const t = new Date(v).getTime();
  return Number.isNaN(t) ? null : t;
}

export const ago = (v: number | string | null | undefined) => { const ms = toMs(v); return ms === null ? "never" : relativeTime(ms); };

export const exact = (v: number | string | null | undefined) => {
  const ms = toMs(v);
  return ms === null ? "" : new Date(ms).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
};

export const METHOD_LABEL: Record<string, string> = {
  password: "Password", passkey: "Passkey", sso: "Single sign-on", oidc: "Single sign-on", saml: "SAML", token: "Access token", invite: "Invitation", reset: "Password reset", setup: "Setup",
};
export const methodLabel = (m: string) => METHOD_LABEL[m] ?? (m ? m[0].toUpperCase() + m.slice(1) : "Unknown");
