// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useFetch } from "@/components/admin/ui";

/** Changing indexes (create, sync, upload, delete) needs catalog.write; the API refuses everything else, so the buttons say so up front. */
export function useCanWrite(): boolean {
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  return me.data?.permissions?.includes("catalog.write") ?? false;
}

export const NEEDS_WRITE = "Requires the catalog.write permission";
