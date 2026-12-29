// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { NextResponse, type NextRequest } from "next/server";

/** Name of the session cookie the API sets (backend/app/auth/config.py SESSION_COOKIE). Only its presence is read here; the API decides whether it is valid. */
const SESSION_COOKIE = "lh_session";

/** `LAKEHOUSE_PUBLIC_SITE=off` removes the public marketing site (landing page, sitemap, request-access form). Read per request, like LAKEHOUSE_AUTH: only the literal `off` (any case, padded or not) counts (backend/app/auth/config.py public_site_enabled). */
function publicSiteOff(): boolean {
  return (process.env.LAKEHOUSE_PUBLIC_SITE ?? "").trim().toLowerCase() === "off";
}

/** No page lives here, so a rewrite to it gives the app's normal 404. */
const NOT_FOUND_PATH = "/_public-site-off";

/**
 * A visitor with no session cookie who opens the home address gets the public landing page (src/app/(public)/forewarden) in the first response, so crawlers
 * and link previews see real content. The address bar keeps `/`. It applies only when sign-in is on (`LAKEHOUSE_AUTH=enabled`, which scripts/start-prod.sh
 * exports to the web server too): with sign-in off every caller is the owner and `/` is always the app. A cookie that is present but expired still gets the app
 * shell, and the gate (components/auth/AuthGate.tsx) then moves the visitor to `/forewarden`.
 *
 * With `LAKEHOUSE_PUBLIC_SITE=off` there is no public site: `/` with no cookie redirects to the sign-in page, `/forewarden` (and its share image) and the sitemap
 * answer 404, and robots.txt disallows everything. Because this runs per request, the switch needs a restart of the web server but no rebuild. The privacy
 * notice (`/logging-notice`) is a signed-out page of the app itself and stays.
 */
export function proxy(request: NextRequest) {
  const path = request.nextUrl.pathname;
  const off = publicSiteOff();
  if (path !== "/") {
    if (!off) return NextResponse.next(); // matched only to be answered while the site is off; otherwise the static route answers untouched
    if (path === "/robots.txt") return new NextResponse("User-agent: *\nDisallow: /\n", { headers: { "Content-Type": "text/plain; charset=utf-8" } });
    const gone = request.nextUrl.clone();
    gone.pathname = NOT_FOUND_PATH;
    gone.protocol = "http:";
    return NextResponse.rewrite(gone);
  }
  const signedOut = process.env.LAKEHOUSE_AUTH === "enabled" && !request.cookies.has(SESSION_COOKIE);
  const response = signedOut && off ? redirectTo(request, "/login") : NextResponse.next();
  if (signedOut && !off) {
    // A clone of the request's own URL stays an internal rewrite. A URL built from `request.url` carries the forwarded scheme and host (https and localhost
    // behind a reverse proxy) and makes Next fetch the page from itself over TLS, which fails with a 500.
    const landing = request.nextUrl.clone();
    landing.pathname = "/forewarden";
    landing.protocol = "http:"; // the web server itself always listens on plain http; a proxy in front of it terminates TLS
    return withPrivateCache(NextResponse.rewrite(landing));
  }
  return withPrivateCache(response);
}

/** Next refuses a relative Location from a proxy, so the address is rebuilt from what the visitor used: behind a reverse proxy `request.url` names the internal host, but the forwarded headers name the public one. */
function redirectTo(request: NextRequest, to: string): NextResponse {
  const host = request.headers.get("x-forwarded-host")?.split(",")[0].trim() || request.headers.get("host") || request.nextUrl.host;
  const proto = request.headers.get("x-forwarded-proto")?.split(",")[0].trim() || request.nextUrl.protocol.replace(":", "");
  return NextResponse.redirect(new URL(to, `${proto}://${host}`));
}

// The same address answers differently with and without a session. Next replaces the headers of a rewritten static page, so only the app shell's answer can
// be marked private here; docs/deploy.md tells operators not to cache HTML for `/` at a CDN.
function withPrivateCache(response: NextResponse): NextResponse {
  response.headers.set("Cache-Control", "private, no-cache");
  return response;
}

export const config = { matcher: ["/", "/forewarden/:path*", "/sitemap.xml", "/robots.txt"] };
