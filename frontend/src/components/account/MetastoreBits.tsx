// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge, type BadgeTone } from "@/components/shell";
import type { Metastore, MetastoreState } from "./MetastoreApi";

const TONE: Record<MetastoreState, BadgeTone> = { running: "ok", starting: "warn", installing: "warn", stopped: "neutral", not_installed: "neutral", error: "err" };
const LABEL: Record<MetastoreState, string> = { running: "Running", starting: "Starting", installing: "Installing", stopped: "Stopped", not_installed: "Not installed", error: "Error" };

/** Running state of a metastore server; a failed start shows its reason underneath. */
export function MetastoreStatus({ metastore: m }: { metastore: Pick<Metastore, "state" | "detail"> }) {
  return (
    <>
      <Badge tone={TONE[m.state]} dot>{LABEL[m.state]}</Badge>
      {m.state === "error" && m.detail && <div className="mt-1 truncate text-xs text-[var(--err)]" title={m.detail}>{m.detail}</div>}
    </>
  );
}

export const METASTORE_BUSY: MetastoreState[] = ["starting", "installing"];
