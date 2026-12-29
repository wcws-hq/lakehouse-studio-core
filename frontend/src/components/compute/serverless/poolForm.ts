// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { isCloud } from "./format";
import type { Config, PoolKind } from "./types";

/** Every field is held as text so a half-typed number is never lost; toConfig converts on submit. */
export type Form = {
  region: string; cpus: string; memory: string; accelerators: string; instance_type: string; disk_gb: string; image: string; spot: boolean;
  idle_minutes: string; idle_action: "stop" | "down"; max_workers: string;
  max_daily_spend: string; hourly_cost: string; python: string; packages: string; setup: string;
};

export function formFrom(c: Config): Form {
  return {
    region: c.region ?? "", cpus: c.cpus ?? "", memory: c.memory ?? "", accelerators: c.accelerators ?? "", instance_type: c.instance_type ?? "",
    disk_gb: String(c.disk_gb), image: c.image ?? "", spot: c.spot,
    idle_minutes: String(c.idle_minutes), idle_action: c.idle_action, max_workers: String(c.max_workers),
    max_daily_spend: c.max_daily_spend == null ? "" : String(c.max_daily_spend), hourly_cost: c.hourly_cost == null ? "" : String(c.hourly_cost),
    python: c.python ?? "", packages: c.packages.join("\n"), setup: c.setup,
  };
}

const text = (s: string) => (s.trim() === "" ? null : s.trim());

/** Build the config sent to the API for a pool type, or the first field that is not a number. */
export function toConfig(f: Form, kind: PoolKind): { config: Partial<Config> } | { field: keyof Form; message: string } {
  const num = (field: keyof Form, optional = false): number | null | { field: keyof Form; message: string } => {
    const raw = String(f[field]).trim();
    if (raw === "") return optional ? null : { field, message: "Enter a number." };
    const n = Number(raw);
    return Number.isFinite(n) ? n : { field, message: "Enter a number." };
  };
  const idle = num("idle_minutes");
  const workers = num("max_workers");
  const disk = num("disk_gb");
  const spend = num("max_daily_spend", true);
  const hourly = num("hourly_cost", true);
  for (const v of [idle, workers, disk, spend, hourly]) if (v !== null && typeof v === "object") return v;

  const config: Partial<Config> = {
    idle_minutes: idle as number, idle_action: f.spot && isCloud(kind) ? "down" : f.idle_action, max_workers: kind === "host" ? 1 : (workers as number),
    max_daily_spend: spend as number | null, python: text(f.python),
    packages: f.packages.split("\n").map((p) => p.trim()).filter(Boolean),
  };
  if (kind === "local") config.hourly_cost = hourly as number | null;
  if (isCloud(kind)) {
    Object.assign(config, {
      region: text(f.region), cpus: text(f.cpus), memory: text(f.memory), accelerators: text(f.accelerators), instance_type: text(f.instance_type),
      image: text(f.image), disk_gb: disk as number, spot: kind === "digitalocean" ? false : f.spot, setup: f.setup,
    });
  }
  return { config };
}
