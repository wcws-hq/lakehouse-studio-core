// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { MetadataRoute } from "next";
import { siteUrl } from "@/lib/site";

/** One public page. Its canonical address is the home address (`/forewarden` serves the same page and points its canonical link at `/`). */
export default function sitemap(): MetadataRoute.Sitemap {
  return [{ url: `${siteUrl()}/` }];
}
