// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type InviteStatus = "pending" | "accepted" | "expired" | "revoked";

export type Invite = {
  id: string;
  email: string;
  status: InviteStatus;
  roles: { id: string; name: string }[];
  groups: { id: string; name: string }[];
  workspaces: string[];
  created_at: string | number;
  created_by: string;
  expires_at: string | number;
  last_sent_at: string | number | null;
  email_sent: boolean;
  send_error: string | null;
  accepted_at: string | number | null;
};

export type InviteList = { items: Invite[]; mail_configured: boolean };

export type InviteResult = {
  email: string;
  ok: boolean;
  error: string | null;
  invite_id: string | null;
  link: string | null;
  email_sent: boolean;
  email_error: string | null;
};

export type InviteResponse = { items: InviteResult[]; mail_configured: boolean };

export type ResendResponse = { link: string; email_sent: boolean; email_error: string | null };

export const INVITE_STATUS: Record<InviteStatus, { label: string; tone: "info" | "ok" | "warn" | "neutral" }> = {
  pending: { label: "Pending", tone: "info" },
  accepted: { label: "Accepted", tone: "ok" },
  expired: { label: "Expired", tone: "warn" },
  revoked: { label: "Revoked", tone: "neutral" },
};

export const EXPIRY_DAYS = [1, 3, 7, 14, 30];

/** Epoch milliseconds of a server time that is epoch seconds or an ISO string. */
export function whenMs(v: string | number | null | undefined): number | null {
  if (v === null || v === undefined || v === "") return null;
  if (typeof v === "number") return v < 1e12 ? v * 1000 : v;
  const t = new Date(v).getTime();
  return Number.isNaN(t) ? null : t;
}

export function fmtDate(v: string | number | null | undefined): string {
  const ms = whenMs(v);
  return ms === null ? "-" : new Date(ms).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
}

export function fmtDay(ms: number): string {
  return new Date(ms).toLocaleDateString(undefined, { month: "long", day: "numeric", year: "numeric" });
}

const EMAIL = /^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$/;

/** Splits free text on whitespace, commas and semicolons into unique addresses, split into the ones that look valid and the ones that do not. */
export function parseEmails(text: string): { valid: string[]; invalid: string[] } {
  const seen = new Set<string>();
  const valid: string[] = [];
  const invalid: string[] = [];
  for (const raw of text.split(/[\s,;]+/)) {
    const e = raw.trim();
    if (!e || seen.has(e.toLowerCase())) continue;
    seen.add(e.toLowerCase());
    (EMAIL.test(e) ? valid : invalid).push(e);
  }
  return { valid, invalid };
}

/** Client-side look at a CSV: how many rows would be sent and the first few. The server does the real parsing. */
export function previewCsv(text: string): { rows: string[][]; count: number; header: boolean } {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const header = lines.length > 0 && !lines[0].includes("@");
  const body = header ? lines.slice(1) : lines;
  const rows = body.map((l) => l.split(",").map((c) => c.trim().replace(/^"|"$/g, "")));
  return { rows: rows.slice(0, 5), count: rows.length, header };
}

export const MAX_CSV_ROWS = 200;
/** Addresses in one pasted list; the server refuses more (use the CSV tab for up to MAX_CSV_ROWS). */
export const MAX_EMAILS = 100;
/** The server refuses a larger CSV (200,000 characters); say so before the file is read into the page. */
export const MAX_CSV_BYTES = 200_000;
