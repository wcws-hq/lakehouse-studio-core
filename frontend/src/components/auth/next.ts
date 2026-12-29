// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Only a path on this site. A fixed base (not window.location, which the server render lacks) makes any absolute or protocol-relative target a different origin. */
export function safeNext(raw: string | null): string {
  if (!raw || !raw.startsWith("/") || /[\\\u0000-\u001f\u007f]/.test(raw)) return "/";
  try {
    const base = "http://localhost";
    const url = new URL(raw, base);
    const path = url.pathname + url.search + url.hash;
    // URL normalisation turns "/.//evil.com" into "//evil.com", which a router treats as another site.
    return url.origin === base && !url.pathname.startsWith("/login") && !path.startsWith("//") ? path : "/";
  } catch {
    return "/";
  }
}
