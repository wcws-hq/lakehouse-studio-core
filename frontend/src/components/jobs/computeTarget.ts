// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Meta, RunOn, ServerlessRunOn } from "./types";

export const isServerless = (r: RunOn | null | undefined): r is ServerlessRunOn => !!r && "serverless" in r;

/** Where a task runs, for display: this server, an SSH host, or a serverless pool. */
export function computeName(r: RunOn | null | undefined, meta: Pick<Meta, "hosts" | "serverless_pools"> | null | undefined): string {
  if (!r) return "This server";
  if (isServerless(r)) return `Serverless: ${meta?.serverless_pools?.find((p) => p.id === r.serverless)?.name ?? r.serverless}`;
  return meta?.hosts.find((h) => h.id === r.host)?.name ?? r.host;
}
