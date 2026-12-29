// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import { errorMessage } from "@/components/workspace/ui";
import type { AppInfo, AppKind } from "./types";

export type CreateBody = {
  name: string;
  template: string | null;
  kind?: AppKind;
  description: string;
  git?: { url: string; provider: string; ref: string | null; ref_type: string; path: string | null } | null;
  resources: { key: string; type: string; resource_id: string; resource_name: string; permission?: string }[];
};

/**
 * Create an app and optionally start it. When the app was created but would not start, `startError` explains why
 * so the caller can still open the new app.
 */
export async function createApp(body: CreateBody, startNow: boolean): Promise<{ app: AppInfo; startError: string | null }> {
  let app = await api<AppInfo>("/api/apps", { method: "POST", body: JSON.stringify(body) });
  toast.success(`Created ${app.name}`);
  if (!startNow) return { app, startError: null };
  try {
    app = await api<AppInfo>(`/api/apps/${app.id}/start`, { method: "POST" });
    return { app, startError: null };
  } catch (e) {
    return { app, startError: errorMessage(e) };
  }
}

export const slugName = (text: string) => text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
