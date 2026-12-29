// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { timeAgo } from "@/components/workspace/ui";
import type { Config, KindInfo, Pool, PoolKind } from "./types";

/** Tooltip of every pool button that is disabled because the caller lacks engines.manage. */
export const NEEDS_MANAGE = "Changing pools needs the engines.manage permission. Ask an admin.";

export function ago(iso: string | null | undefined): string {
  if (!iso) return "Never";
  return timeAgo(Date.parse(iso)) || "Never";
}

export function stamp(iso: string | null | undefined): string {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
}

export function money(n: number | null | undefined): string {
  if (n == null) return "";
  if (n > 0 && n < 0.01) return "<$0.01";
  return `$${n.toFixed(2)}`;
}

export function duration(start: string | null, end: string | null): string {
  if (!start) return "";
  const s = Math.max(0, Math.round(((end ? Date.parse(end) : Date.now()) - Date.parse(start)) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

const CLOUD_KINDS: PoolKind[] = ["aws", "gcp", "azure", "digitalocean"];
export const isCloud = (kind: PoolKind) => CLOUD_KINDS.includes(kind);

export function kindLabel(kinds: KindInfo[] | undefined, kind: PoolKind): string {
  return kinds?.find((k) => k.kind === kind)?.label ?? kind;
}

export function idlePolicy(c: Config): string {
  return `After ${c.idle_minutes} min without work the cluster is ${c.idle_action === "stop" ? "stopped (the disk is kept and it restarts warm)" : "deleted"}.`;
}

export function spendText(p: Pick<Pool, "spent_today" | "daily_limit">): string {
  return p.daily_limit == null ? money(p.spent_today) : `${money(p.spent_today)} of ${money(p.daily_limit)}`;
}
