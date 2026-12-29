// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { createContext, useContext } from "react";

export const MANAGE_PERMISSION = "ai.governance.manage";
export const READ_PERMISSION = "ai.activity.read";

export type AiAccess = { canManage: boolean; canRead: boolean };

/** What the signed-in person may do in AI governance. The shell provides it once whoami has answered; pages under it always see a value. */
export const AiAccessContext = createContext<AiAccess | null>(null);

export function useAiAccess(): AiAccess {
  const access = useContext(AiAccessContext);
  if (!access) throw new Error("useAiAccess must be used inside the AI governance shell");
  return access;
}
