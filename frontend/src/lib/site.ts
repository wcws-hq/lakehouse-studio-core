// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

const FALLBACK = "http://localhost:3000";

/**
 * The public address of this web app, without a trailing slash: used for the canonical link, Open Graph URLs, the sitemap and structured data of the
 * public landing page. Taken from `NEXT_PUBLIC_SITE_URL`, else `LAKEHOUSE_PUBLIC_URL` (the variable the platform already uses), else the API address the
 * web app was built for (`NEXT_PUBLIC_API_URL`: behind the reverse proxy in docs/deploy.md the API and the web app share one host name).
 */
export function siteUrl(): string {
  const explicit = webOrigin(process.env.NEXT_PUBLIC_SITE_URL) ?? webOrigin(process.env.LAKEHOUSE_PUBLIC_URL);
  if (explicit) return explicit.origin;
  // The local API and web server have separate ports. Only a reverse proxy shares their origin.
  const api = webOrigin(process.env.NEXT_PUBLIC_API_URL);
  if (!api || /^(localhost|127(?:\.\d+){3}|\[::1\]|0\.0\.0\.0)$/.test(api.hostname)) return FALLBACK;
  return api.origin;
}

function webOrigin(raw: string | undefined) {
  const url = raw && URL.canParse(raw) ? new URL(raw) : null;
  return url?.protocol === "https:" || url?.protocol === "http:" ? url : null;
}
