// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from "@/app/lib";
import type { Env } from "@/components/env/types";

export type EnvPatch = Partial<Pick<Env, "name" | "description" | "color" | "protected" | "read_only" | "require_confirm" | "deploy_freeze" | "settings_editors" | "run_schedulers"
  | "idle_stop_minutes" | "dbt_target" | "dbt_schema_suffix" | "default_engine" | "default_warehouse" | "readonly_allow" | "is_default">>;

export function patchEnv(slug: string, body: EnvPatch): Promise<Env> {
  return api<Env>(`/api/environments/${slug}`, { method: "PATCH", body: JSON.stringify(body) });
}

/** One entry per non-empty line, trimmed and without duplicates. */
export function lines(text: string): string[] {
  return [...new Set(text.split("\n").map((l) => l.trim()).filter(Boolean))];
}
