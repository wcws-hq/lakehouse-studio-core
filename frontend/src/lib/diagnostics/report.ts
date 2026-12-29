// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { recentSteps, recentTraceId } from "./capture";
import { getConfig } from "./config";
import { routeTemplate } from "./route";
import { scrub } from "./scrub";

/**
 * "Report a problem": POST /api/diagnostics/reports with the person's optional note, the last 50 steps (page changes, clicks by label, API calls),
 * the most recent trace id, the route template and the release. No screenshot, no typed text, no data contents.
 * It uses its own `fetch` so it also works on the crash page, where there are no providers. The same `clientId` sent twice creates one report.
 */

export const REPORT_MAX = 2000;
/** What a report carries, in the words shown to the person. */
export const REPORT_ATTACHMENT = "The last 50 steps (page changes, clicks by label, API calls) and a reference ID. No screenshots, no typed text, no data contents.";
const TIMEOUT_MS = 15_000;

type ReportReceipt = { id: number; created: boolean };

/** Sends the report. Rejects with a readable message; the caller keeps its `clientId` so a retry cannot create a second report. */
export async function sendReport(base: string, clientId: string, message: string): Promise<ReportReceipt> {
  const note = scrub(message.trim(), REPORT_MAX);
  const traceId = recentTraceId();
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS);
  try {
    const res = await fetch(`${base}/api/diagnostics/reports`, {
      method: "POST", credentials: "include", signal: ctl.signal, headers: { "content-type": "application/json" },
      body: JSON.stringify({
        client_id: clientId,
        ...(note ? { message: note } : {}),
        ...(traceId ? { trace_id: traceId } : {}),
        route: routeTemplate(window.location.pathname),
        release: getConfig().release,
        breadcrumbs: recentSteps(),
      }),
    });
    if (!res.ok) {
      const body: { detail?: unknown } | null = await res.json().catch(() => null);
      throw new Error(res.status === 401 ? "Sign in to send a report." : typeof body?.detail === "string" ? body.detail : `The report could not be sent (HTTP ${res.status}).`);
    }
    const receipt: Partial<ReportReceipt> | null = await res.json().catch(() => null);
    return { id: typeof receipt?.id === "number" ? receipt.id : 0, created: receipt?.created !== false };
  } catch (e) {
    if (e instanceof Error && e.name === "AbortError") throw new Error("The report timed out. Try again.");
    if (e instanceof TypeError) throw new Error("Could not reach the server. Check your connection and try again.");
    throw e;
  } finally {
    clearTimeout(timer);
  }
}
