// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useFetch } from "../shared";

/** What the signed-in person may do with suites: edit them (catalog.write) and write SQL checks (sql.execute). */
export function useAccess(): { canWrite: boolean; canSql: boolean } {
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  const perms = me.data?.permissions ?? [];
  return { canWrite: perms.includes("catalog.write"), canSql: perms.includes("sql.execute") };
}
