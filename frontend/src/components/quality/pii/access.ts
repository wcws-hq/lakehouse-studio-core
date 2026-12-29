// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useFetch } from "../shared";

/** What the signed-in person may do here: scan and tag (catalog.write) and erase data subjects (pii.erase, administrators). */
export function usePiiAccess(): { canWrite: boolean; canErase: boolean } {
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  const perms = me.data?.permissions ?? [];
  return { canWrite: perms.includes("catalog.write"), canErase: perms.includes("pii.erase") };
}
