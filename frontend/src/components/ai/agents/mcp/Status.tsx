// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { StatusDot, type BadgeTone } from "@/components/shell";
import type { McpServer, McpStatus } from "./types";

const TONE: Record<McpStatus, BadgeTone> = { connected: "ok", error: "err", disabled: "neutral", unknown: "warn" };
const LABEL: Record<McpStatus, string> = { connected: "Connected", error: "Error", disabled: "Disabled", unknown: "Not checked" };

export function ServerStatus({ server, showError = true }: { server: Pick<McpServer, "status" | "error">; showError?: boolean }) {
  return (
    <span className="flex min-w-0 items-center gap-2" title={server.error ?? undefined}>
      <StatusDot tone={TONE[server.status]} />
      <span className="shrink-0">{LABEL[server.status]}</span>
      {showError && server.error && <span className="min-w-0 truncate text-[12px] text-[var(--err)]">{server.error}</span>}
    </span>
  );
}
