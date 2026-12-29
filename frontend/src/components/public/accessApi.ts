// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { API } from "@/app/lib";

/*
 * The two public calls of the landing page, GET /api/access-requests/form and POST /api/access-requests. They deliberately do not use `api()` from app/lib:
 * that helper raises toasts, retries and reports 401s to the session gate, and this page has no session. These calls carry no cookies, never throw and
 * give up after TIMEOUT_MS.
 */

const TIMEOUT_MS = 15_000;

export const TEAM_SIZES = [
  { value: "1-10", label: "1 to 10 people" },
  { value: "11-50", label: "11 to 50 people" },
  { value: "51-200", label: "51 to 200 people" },
  { value: "201-1000", label: "201 to 1,000 people" },
  { value: "1000+", label: "More than 1,000 people" },
] as const;

export type FormInfo = { open: boolean; token: string | null; minSeconds: number; message: string | null; fetchedAt: number };

export type RequestBody = {
  name: string;
  email: string;
  company: string;
  role: string;
  team_size: string;
  intent: string;
  consent: boolean;
  token: string;
  website: string;
};

export type SubmitResult =
  | { kind: "ok"; message: string }
  | { kind: "invalid"; detail: string; fields: Record<string, string> }
  | { kind: "token" }
  | { kind: "closed" }
  | { kind: "refused" }
  | { kind: "too_large" }
  | { kind: "rate_limited"; seconds: number | null }
  | { kind: "server" }
  | { kind: "network" };

async function call(path: string, init: RequestInit): Promise<Response | null> {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS);
  try {
    return await fetch(`${API}${path}`, { ...init, signal: ctl.signal, credentials: "omit", cache: "no-store" });
  } catch {
    return null; // offline, refused, blocked by the browser or timed out: all one case for the visitor
  } finally {
    clearTimeout(timer);
  }
}

async function readJson(res: Response): Promise<Record<string, unknown>> {
  try {
    const body: unknown = await res.json();
    return body && typeof body === "object" ? (body as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

/** The form's state: whether requests are open, and a signed token that the submission must carry. Null when the API could not be reached or answered badly. */
export async function fetchForm(): Promise<FormInfo | null> {
  const res = await call("/api/access-requests/form", { method: "GET", headers: { accept: "application/json" } });
  if (!res || !res.ok) return null;
  const body = await readJson(res);
  if (typeof body.open !== "boolean") return null;
  return {
    open: body.open,
    token: typeof body.token === "string" ? body.token : null,
    minSeconds: typeof body.min_seconds === "number" && body.min_seconds >= 0 ? body.min_seconds : 3,
    message: typeof body.message === "string" ? body.message : null,
    fetchedAt: Date.now(),
  };
}

/** Seconds to wait from the Retry-After header; when a proxy hides the header, from the "N seconds" in the message. */
function retryAfter(res: Response, detail: string): number | null {
  const header = Number(res.headers.get("retry-after"));
  if (Number.isFinite(header) && header > 0) return Math.ceil(header);
  const said = /(\d+)\s*seconds?/i.exec(detail);
  return said ? Number(said[1]) : null;
}

export async function submitRequest(body: RequestBody): Promise<SubmitResult> {
  const res = await call("/api/access-requests", { method: "POST", headers: { "content-type": "application/json", accept: "application/json" }, body: JSON.stringify(body) });
  if (!res) return { kind: "network" };
  const data = await readJson(res);
  const detail = typeof data.detail === "string" ? data.detail : "";
  const code = typeof data.code === "string" ? data.code : "";
  if (res.status === 202) return { kind: "ok", message: typeof data.message === "string" && data.message ? data.message : "Thanks. If your request fits, an administrator will email you." };
  if (res.status === 400) {
    if (code === "token") return { kind: "token" };
    const fields: Record<string, string> = {};
    if (data.fields && typeof data.fields === "object") {
      for (const [key, value] of Object.entries(data.fields)) if (typeof value === "string") fields[key] = value;
    }
    return { kind: "invalid", detail, fields };
  }
  if (res.status === 403) return code === "closed" ? { kind: "closed" } : { kind: "refused" };
  if (res.status === 413) return { kind: "too_large" };
  if (res.status === 429) return { kind: "rate_limited", seconds: retryAfter(res, detail) };
  return { kind: "server" };
}
