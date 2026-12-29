// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Hue } from "@/components/shell";

export type AppStatus = "stopped" | "starting" | "running" | "crashed";
export type AppKind = "streamlit" | "fastapi" | "flask";

type GitInfo = { url: string; provider: string | null; ref: string | null; ref_type: string | null; path: string | null; commit: string | null };

export type AppResource = { key: string; type: string; resource_id: string; resource_name: string; permission: string };

export type Deployment = {
  id: string;
  app_id: string;
  created_at: number;
  finished_at: number | null;
  status: "deploying" | "succeeded" | "failed";
  source: "workspace" | "git";
  commit_sha: string | null;
  error: string | null;
};

export type AppInfo = {
  id: string;
  name: string;
  template: string;
  kind: AppKind;
  description: string;
  created_by: string;
  starred: boolean;
  status: AppStatus;
  port: number | null;
  pid: number | null;
  exit_code: number | null;
  created_at: number;
  updated_at: number;
  started_at: number | null;
  uptime_seconds: number | null;
  proxy_path: string;
  direct_url: string | null;
  directory: string | null;
  can_manage: boolean;
  git: GitInfo | null;
  resources: AppResource[];
  last_deployment: Deployment | null;
  /** Whether the running app is confined by the execution sandbox. Null while it is stopped (or was started before the server restarted). */
  sandboxed: boolean | null;
};

type TemplateResource = { key: string; type: string; description: string };
export type Template = {
  id: string;
  name: string;
  kind: AppKind;
  category: "hello" | "dashboard";
  description: string;
  resources: TemplateResource[];
  files: string[];
};
export type ResourceType = { type: string; label: string; permissions: string[] };
export type AppFile = { path: string; size: number; modified: number };
export type EnvVar = { key: string; value: string };

export const KIND_LABEL: Record<AppKind, string> = { streamlit: "Streamlit", fastapi: "FastAPI", flask: "Flask" };
export const KIND_HUE: Record<AppKind, Hue> = { streamlit: "rose", fastapi: "emerald", flask: "blue" };
export const MASK = "••••";

export const isActive = (a: Pick<AppInfo, "status">) => a.status === "starting" || a.status === "running";

/** What the process is doing, shown in the list and on the detail page. "Running" is only reported once the app answers on its port. */
export const COMPUTE_STATE: Record<AppStatus, { label: string; tone: "ok" | "warn" | "neutral" | "err" }> = {
  running: { label: "Running", tone: "ok" },
  starting: { label: "Starting", tone: "warn" },
  stopped: { label: "Stopped", tone: "neutral" },
  crashed: { label: "Crashed", tone: "err" },
};
