// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { MetadataRoute } from "next";
import { siteUrl } from "@/lib/site";

/** Only the public landing page may be indexed. Everything else is the signed-in app or an account page. A crawler has no session, so `/` shows it the landing page. */
export default function robots(): MetadataRoute.Robots {
  return {
    rules: [{ userAgent: "*", allow: ["/$", "/forewarden$"], disallow: "/" }],
    sitemap: `${siteUrl()}/sitemap.xml`,
  };
}
