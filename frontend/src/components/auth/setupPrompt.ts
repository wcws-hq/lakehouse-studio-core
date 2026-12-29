// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { AuthStatus } from "./session";

/** The first-run wizard is offered once per sign-in (per browser tab): this remembers for which user it was already offered. */
const KEY = "ls-setup-prompted";

/** True when the signed-in owner still has the wizard to finish or skip and has not been sent to it yet. */
export function setupPromptDue(status: AuthStatus): boolean {
  const user = status.user;
  if (!status.authenticated || !user || !status.setup_wizard_pending || user.password_change_required) return false;
  try { return sessionStorage.getItem(KEY) !== user.id; } catch { return false; }
}

export function markSetupPrompted(userId: string): void {
  try { sessionStorage.setItem(KEY, userId); } catch { /* storage unavailable: the owner is offered the wizard again on the next page load */ }
}

/** Called on sign out so the next owner sign-in is offered the wizard again. */
export function resetSetupPrompt(): void {
  try { sessionStorage.removeItem(KEY); } catch { /* nothing was stored */ }
}
