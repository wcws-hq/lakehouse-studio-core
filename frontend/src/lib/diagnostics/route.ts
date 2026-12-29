// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Turns an address into a route template so diagnostics never carry a raw URL: ids, uuids, hex, emails and long opaque segments become `:id`,
 * the query string and fragment are dropped, depth and length are capped. `/jobs/123/runs/9f2c...` becomes `/jobs/:id/runs/:id`.
 * Pure TypeScript with no imports (run by scripts/test-diagnostics.mjs under plain Node). Idempotent.
 */

const ID = ":id";
const MORE = "*";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const NUMERIC = /^\d+(?:\.\d+)*$/;
const HEX = /^[0-9a-f]{8,}$/i;
const TOKENISH = /^[A-Za-z0-9_-]{20,}={0,2}$/;
const MAX_SEGMENT = 40;

function isId(segment: string): boolean {
  if (segment === ID || segment === MORE) return false;
  if (NUMERIC.test(segment) || UUID.test(segment) || HEX.test(segment)) return true;
  if (segment.includes("@") || /%40/i.test(segment)) return true;
  if (segment.length > MAX_SEGMENT) return true;
  return TOKENISH.test(segment) && /\d/.test(segment) && /[A-Za-z]/.test(segment);
}

/** One path segment, safe to keep: ids replaced, odd characters made harmless, length bounded. */
function templateSegment(segment: string): string {
  if (isId(segment)) return ID;
  return segment.replace(/[^\w.~:@%*()+,;=!$&'-]/g, "_");
}

/** The path part of an address or path: origin, query and fragment removed. */
function pathOf(input: string): string {
  const noQuery = input.replace(/[?#][\s\S]*$/, "");
  const noOrigin = noQuery.replace(/^[a-z][a-z0-9+.-]*:\/\/[^/]*/i, "");
  return noOrigin.startsWith("/") ? noOrigin : `/${noOrigin}`;
}

function build(input: unknown, maxDepth: number, maxLength: number): string {
  if (typeof input !== "string" || input === "") return "/";
  const segments = pathOf(input.slice(0, maxLength * 8)).split("/").filter((p) => p !== "").map(templateSegment);
  let more = segments.length > maxDepth;
  if (more) segments.length = maxDepth;
  // the whole template, with its `/*` marker, stays within maxLength
  while (segments.length > 0 && `/${segments.join("/")}`.length + (more ? 2 : 0) > maxLength) { segments.pop(); more = true; }
  const joined = segments.length > 0 ? `/${segments.join("/")}` : "";
  if (more) return `${joined}/${MORE}`;
  return joined || "/";
}

/** `/jobs/123/runs/9f2c...?tab=x#top` becomes `/jobs/:id/runs/:id`. At most 8 segments and 120 characters; the rest is cut and marked `/*`. */
export function routeTemplate(pathname: unknown): string {
  return build(pathname, 8, 120);
}

/** The template of an API call: `/api/jobs/12?x=1` becomes `/api/jobs/:id`; an absolute URL loses its origin first. At most 10 segments and 160 characters. */
export function apiRouteTemplate(path: unknown): string {
  return build(path, 10, 160);
}
