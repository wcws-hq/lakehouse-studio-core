// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge } from "@/components/shell";
import { STATUS_LABEL, STATUS_TONE } from "@/components/env/envColor";
import type { Workspace } from "./WorkspaceApi";

/** Running state of a workspace; a suspended one shows that first, because it will not start until resumed. */
export function WorkspaceStatus({ workspace: w }: { workspace: Workspace }) {
  if (w.suspended) return <Badge tone="warn" dot>Suspended</Badge>;
  return (
    <>
      <Badge tone={STATUS_TONE[w.status]} dot>{STATUS_LABEL[w.status]}</Badge>
      {w.status === "error" && w.last_error && <div className="mt-1 truncate text-xs text-[var(--err)]" title={w.last_error}>{w.last_error}</div>}
    </>
  );
}

/** "12.5" hours or "1,204" queries; null means the account has no record for the figure. */
export function figure(value: number | null | undefined, digits = 0): string {
  return value == null ? "Not recorded" : value.toLocaleString(undefined, { maximumFractionDigits: digits });
}
