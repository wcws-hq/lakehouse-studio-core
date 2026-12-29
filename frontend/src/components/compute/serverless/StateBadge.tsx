// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Badge, type BadgeTone } from "@/components/shell";
import type { ClusterState, Pool, RunStatus } from "./types";

export function PoolStateBadge({ pool }: { pool: Pick<Pool, "state" | "up"> }) {
  if (pool.state === "UP") return <Badge tone="ok" dot>Running ({pool.up})</Badge>;
  if (pool.state === "INIT") return <Badge tone="info" dot>Starting</Badge>;
  return <Badge tone="neutral" dot>Scaled to zero</Badge>;
}

const CLUSTER_TONE: Record<ClusterState, BadgeTone> = { INIT: "info", UP: "ok", STOPPED: "neutral", DOWN: "neutral", FAILED: "err" };

export function ClusterStateBadge({ state }: { state: ClusterState }) {
  return <Badge tone={CLUSTER_TONE[state]} dot>{state}</Badge>;
}

const RUN_TONE: Record<RunStatus, BadgeTone> = { queued: "neutral", starting: "info", running: "info", success: "ok", failed: "err", cancelled: "warn", refused: "err" };

export function RunStatusBadge({ status }: { status: RunStatus }) {
  return <Badge tone={RUN_TONE[status]} dot>{status[0].toUpperCase() + status.slice(1)}</Badge>;
}
