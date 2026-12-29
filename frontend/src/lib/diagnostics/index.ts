// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { recentSteps, recentTraceId, recordApiCall, recordBoundary, recordBreadcrumb, recordCrash, recordNavigation, refreshConfig, setAuthenticated, startCapture, stopCapture } from "./capture";

/**
 * Errors, activity and breadcrumbs for support and security. Every call is safe: nothing here throws, blocks, or reports its own failures.
 * What is collected and what never is: see /logging-notice and the header of scrub.ts and breadcrumbs.ts.
 */
export { LOGGING_NOTICE, getConfigState, subscribeConfig, type ConfigState } from "./config";
export { REPORT_ATTACHMENT, REPORT_MAX, sendReport } from "./report";
export { randomId } from "./env";

export const diag = {
  /** Installs the capture hooks (once). Called by the DiagnosticsProvider. */
  start: startCapture,
  stop: stopCapture,
  /** Tells diagnostics whether a person is signed in; switches between the full and the crash-only mode without a reload. */
  setAuthenticated,
  /** A page change (pathname only; it becomes a route template). */
  navigate: recordNavigation,
  /** One step of the visit: `diag.breadcrumb("flag", "Word wrap: on")`. */
  breadcrumb: recordBreadcrumb,
  /** A finished API call (from `api()` and `responseError`). */
  apiCall: recordApiCall,
  /** A render failure caught by an error boundary. */
  boundary: recordBoundary,
  /** A crash with no app running (global-error): starts capture itself and sends at once. */
  crash: recordCrash,
  /** The last 50 steps, oldest first, for a problem report. */
  steps: recentSteps,
  /** The trace id of the most recent API call that mattered, for a reference id. */
  traceId: recentTraceId,
  refreshConfig,
};
