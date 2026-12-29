// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { copyText, toast } from "@/components/shell/toast";
import { diag } from "@/lib/diagnostics";

export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/**
 * An API failure; `status` is the HTTP status so callers can tell a governance denial (403) from a syntax error.
 * `traceId` is the server's `X-Trace-Id` for the failed request, the id support or the logs can search for.
 * `retryAfter` is the number of seconds the server asked the caller to wait (the `Retry-After` header of a 429), when it said so.
 */
export class ApiError extends Error {
  /** True once the `api()` helper has shown this failure as a toast, so a catch block that toasts again stays quiet. */
  reported = false;
  constructor(message: string, readonly status: number, readonly traceId?: string, readonly retryAfter?: number) {
    super(message);
  }
}

/** Seconds to wait from the `Retry-After` header; when a proxy hides the header from the browser, from the "Try again in N seconds" sentence of the message. */
function retryAfterSeconds(res: Response, message: string): number | undefined {
  if (res.status !== 429) return undefined;
  const header = Number(res.headers.get("retry-after"));
  if (Number.isFinite(header) && header > 0) return Math.ceil(header);
  const said = /(\d+)\s*seconds?/i.exec(message);
  return said ? Number(said[1]) : undefined;
}

/**
 * `quiet` keeps a failed call from raising an error toast. Every non-GET call toasts its failure by default (the server's own
 * message), so use `quiet` only where the caller renders the error itself: inline form validation, or a result pane that
 * shows the failure in place (a failed query, a failed notebook cell).
 */
/** `onHeaders` receives the response headers of a successful call (a bare-array list carries its next page token in `X-Next-Page-Token`). */
export type ApiInit = RequestInit & { quiet?: boolean; onHeaders?: (headers: Headers) => void };

type Violation = { loc?: (string | number)[]; msg?: string };

/** FastAPI answers a rejected body with a list of violations; show them as "field: problem" lines instead of raw JSON. */
function errorMessage(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0 && detail.every((d) => d && typeof d === "object" && typeof (d as Violation).msg === "string")) {
    return (detail as Violation[]).map((d) => {
      const field = (d.loc ?? []).filter((p) => p !== "body" && p !== "query").join(".");
      return field ? `${field}: ${d.msg}` : String(d.msg);
    }).join("; ");
  }
  return detail === undefined || detail === null ? "" : JSON.stringify(detail);
}

/**
 * Toast options for a failed call. A 429 shows the server's message alone (it already says how long to wait); any other failure with a trace id
 * carries a second line "Reference ID: <first 8 characters>" and a button that copies the whole id, so support can find the exact request.
 * A failure that never reached the server (status 0) has no id and no reference line.
 */
function failureToast(err: ApiError) {
  if (err.status === 429) return { key: "rate-limited" };
  if (!err.traceId) return {};
  const id = err.traceId;
  return { description: `Reference ID: ${id.slice(0, 8)}`, action: { label: "Copy reference ID", onClick: () => { void copyText(id, "Reference ID"); } } };
}

/** `fetch` that retries (up to 6 tries, 2 s apart) while the API answers 503 "MLflow is starting": the tracking server starts on first use and takes a while. */
export async function fetchRetrying(url: string, init?: RequestInit): Promise<Response> {
  for (let attempt = 0; ; attempt++) {
    const res = await fetch(url, init);
    if (res.status !== 503 || attempt >= 5 || init?.signal?.aborted) return res;
    if (!(await res.clone().text().catch(() => "")).includes("MLflow is starting")) return res;
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}

/** Reads the failure out of a response: the server's message, trace id and retry hint. Reports nothing. */
async function readFailure(res: Response): Promise<ApiError> {
  const body: { detail?: unknown } | null = await res.json().catch(() => null);
  const message = errorMessage(body?.detail) || res.statusText || `The API answered HTTP ${res.status}.`;
  return new ApiError(message, res.status, res.headers.get("x-trace-id") ?? undefined, retryAfterSeconds(res, message));
}

/**
 * The ApiError of a failed response, for callers that use `fetch` directly (downloads, uploads, streams). A proxy or crashed server answers HTML,
 * nothing, or a JSON value that is not an object, and HTTP/2 has no status text: the message then falls back to the status code, never blank.
 * The failure is also handed to diagnostics (a Response does not carry its request method or timing, so `method` defaults to GET and the duration is unknown).
 */
export async function responseError(res: Response, method = "GET"): Promise<ApiError> {
  const err = await readFailure(res);
  diag.apiCall({ method, path: res.url, status: res.status, durationMs: 0, traceId: err.traceId, requestId: res.headers.get("x-request-id"), error: err });
  return err;
}

export async function api<T>(path: string, init?: ApiInit): Promise<T> {
  const { quiet, onHeaders, ...fetchInit } = init ?? {};
  const method = (fetchInit.method ?? "GET").toUpperCase();
  const toasts = !quiet && method !== "GET";
  const started = Date.now();
  const elapsed = () => Date.now() - started;
  let res: Response;
  try {
    res = await fetchRetrying(`${API}${path}`, { ...fetchInit, headers: { "content-type": "application/json", ...fetchInit.headers } });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e; // the caller cancelled: not a failure
    const err = new ApiError("Could not reach the Lakehouse Studio API. Check that it is running.", 0);
    diag.apiCall({ method, path, status: 0, durationMs: elapsed(), error: err, timedOut: e instanceof DOMException && e.name === "TimeoutError" });
    if (toasts) { toast.error(err.message, { key: "api-unreachable" }); err.reported = true; }
    throw err;
  }
  const requestId = res.headers.get("x-request-id");
  if (!res.ok) {
    const err = await readFailure(res);
    diag.apiCall({ method, path, status: res.status, durationMs: elapsed(), traceId: err.traceId, requestId, error: err });
    if (toasts && res.status !== 401) { toast.error(err.message, failureToast(err)); err.reported = true; } // a 401 sends the user to the login page instead
    throw err;
  }
  const traceId = res.headers.get("x-trace-id");
  onHeaders?.(res.headers);
  if (res.status === 204) { // DELETE endpoints answer 204 with no body
    diag.apiCall({ method, path, status: res.status, durationMs: elapsed(), traceId, requestId });
    return undefined as T;
  }
  try {
    const data: T = await res.json();
    diag.apiCall({ method, path, status: res.status, durationMs: elapsed(), traceId, requestId });
    return data;
  } catch {
    // An empty, truncated or HTML 200 (a proxy in front of the API): raise a readable failure instead of the parser's own message.
    const err = new ApiError("The API sent a reply that could not be read. Try again.", res.status, traceId ?? undefined);
    diag.apiCall({ method, path, status: res.status, durationMs: elapsed(), traceId, requestId, error: err, unreadable: true });
    if (toasts) { toast.error(err.message, failureToast(err)); err.reported = true; }
    throw err;
  }
}

const withToken = (path: string, token: string) => `${path}${path.includes("?") ? "&" : "?"}page_token=${encodeURIComponent(token)}`;

/**
 * Every item of a list route that answers a bare JSON array and pages with the `X-Next-Page-Token` header: reads page after page until the token is gone (at most `maxPages`
 * pages). For a screen that needs the whole list (a picker, a schema browser); a long list that a person scrolls should use "Load more" instead.
 */
export async function apiAll<T>(path: string, maxPages = 50): Promise<T[]> {
  const out: T[] = [];
  let token: string | null = null;
  for (let i = 0; i < maxPages; i++) {
    let next: string | null = null;
    out.push(...await api<T[]>(token ? withToken(path, token) : path, { onHeaders: (h) => { next = h.get("x-next-page-token"); } }));
    if (!next) break;
    token = next;
  }
  return out;
}

/** The same for a list route that answers an object (`{ items: [...], next_page_token }`): the first answer with the list under `key` holding every page's items. */
export async function apiAllItems<B extends object>(path: string, key: string, maxPages = 50): Promise<B> {
  const body = await api<B>(path);
  const list = (body as Record<string, unknown>)[key] as unknown[];
  let token = (body as { next_page_token?: string }).next_page_token;
  for (let i = 1; token && i < maxPages; i++) {
    const more = await api<B>(withToken(path, token));
    list.push(...((more as Record<string, unknown>)[key] as unknown[]));
    token = (more as { next_page_token?: string }).next_page_token;
  }
  return body;
}
