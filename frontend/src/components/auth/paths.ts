// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Pages that render without app chrome and are reachable without a session. `/embed` holds the dashboards other sites frame: a visitor without a session sees a sign-in prompt inside the frame, never the sign-in form. */
const PUBLIC = ["/login", "/setup", "/invite", "/forgot-password", "/reset-password", "/logged-out", "/no-access", "/session-expired", "/logging-notice", "/embed"];
/** Pages that render without app chrome but need a session. The setup summary is a document meant for printing, so it has no top bar or sidebar. */
const CHROMELESS_SIGNED_IN = ["/workspaces", "/confirm-email", "/get-started/summary", "/authorize"];

function under(path: string, bases: string[]): boolean {
  return bases.some((b) => path === b || path.startsWith(`${b}/`));
}

/** The route group of the public landing page (src/app/(public)). Its pages are reachable without a session and without app chrome, so the gate renders them at once and sends signed-in users to the app. */
const LANDING_SEGMENT = "(public)";

/** Whether the first route segment under the root layout is the public landing group. A rewrite of `/` to `/forewarden` (src/proxy.ts) lands here too, because the segment comes from the matched route, not the address bar. */
export function isLandingSegment(segment: string | null): boolean {
  return segment === LANDING_SEGMENT;
}

/** No session needed and no app chrome: the gate neither redirects to the sign-in page nor draws the top bar. */
export function isPublicPath(path: string | null): boolean {
  return !!path && under(path, PUBLIC);
}

/** No app chrome (top bar, sidebar): the public pages plus the workspace picker. */
export function isChromelessPath(path: string | null): boolean {
  return !!path && (under(path, PUBLIC) || under(path, CHROMELESS_SIGNED_IN));
}
