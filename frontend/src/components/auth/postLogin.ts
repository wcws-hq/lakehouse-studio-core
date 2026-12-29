// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from "@/app/lib";

type WorkspaceList = {
  items: { slug: string }[];
  default_slug: string | null;
  current_slug: string | null;
  needs_choice: boolean;
  account_admin: boolean;
  /** False when the API runs without the launcher (no environments): there is nothing to choose. */
  managed: boolean;
};

/**
 * Where a user who just signed in goes. Without environments (`managed` false) straight to `next`. No workspace and not an account admin:
 * the no-access page. An account admin without a workspace: the account console. Several workspaces and no default: the picker
 * (which returns to `next`). Otherwise the default (or current) workspace is entered and the user lands on `next`.
 */
async function postLoginDestination(next: string): Promise<string> {
  let list: WorkspaceList;
  try {
    list = await api<WorkspaceList>("/api/auth/workspaces", { quiet: true });
  } catch {
    return next; // the list is a convenience: the app itself shows a real problem
  }
  if (list.managed === false) return next;
  if (list.items.length === 0) return list.account_admin ? "/account" : "/no-access";
  if (list.needs_choice) return `/workspaces?next=${encodeURIComponent(next)}`;
  const slug = list.default_slug ?? list.current_slug ?? list.items[0]?.slug;
  if (slug && slug !== list.current_slug) {
    try {
      await api("/api/environments/switch", { method: "POST", quiet: true, body: JSON.stringify({ slug }) });
    } catch { /* the workspace stays as it was; the app shows its own error if it is unusable */ }
  }
  return next;
}

/** Sends a user who just signed in to the right place (see postLoginDestination). Used by the sign in page and by the invitation page. */
export async function routeAfterSignIn(router: { replace: (href: string) => void }, next: string): Promise<void> {
  router.replace(await postLoginDestination(next));
}
