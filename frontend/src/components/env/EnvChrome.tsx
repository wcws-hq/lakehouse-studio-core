// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { CSSProperties } from "react";
import { Lock, ShieldAlert, Snowflake } from "lucide-react";
import { Badge } from "@/components/shell";
import { envColorVar, isProductionEnv } from "./envColor";
import { useEnvironment } from "./envStore";

/** 2px strip in the environment color along the very top of the window. Only production has it: every other environment is told apart by the orange wash of the bar (below). */
export function EnvAccentLine() {
  const { managed, current } = useEnvironment();
  if (!managed || !current || !isProductionEnv(current.slug)) return null;
  return <div aria-hidden className="h-0.5 shrink-0" style={{ background: envColorVar(current.color) }} />;
}

/**
 * The top bar's own style: outside production the bar carries a soft wash in the environment's own color tag (Settings, Environments: set Development to Amber for orange),
 * no border and no line, so nobody mistakes a development, test or staging environment for production and each one stays distinguishable from the others.
 * In production, and on a workspace without environments, the bar is unchanged (undefined).
 */
export function useEnvHeaderStyle(): CSSProperties | undefined {
  const { managed, current } = useEnvironment();
  if (!managed || !current || isProductionEnv(current.slug)) return undefined;
  const color = envColorVar(current.color);
  return {
    background: `linear-gradient(90deg, color-mix(in srgb, ${color} 20%, var(--shell)), color-mix(in srgb, ${color} 9%, var(--shell)) 45%, color-mix(in srgb, ${color} 16%, var(--shell)))`,
  };
}

/** A small pill with the environment's name, in its color, next to the logo outside production. */
export function EnvPill() {
  const { managed, current } = useEnvironment();
  if (!managed || !current || isProductionEnv(current.slug)) return null;
  const color = envColorVar(current.color);
  return (
    <span className="ml-1 hidden items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold uppercase tracking-[0.06em] md:inline-flex"
      style={{ color, background: `color-mix(in srgb, ${color} 16%, transparent)` }}>
      <span aria-hidden className="size-1.5 rounded-full" style={{ background: color, boxShadow: `0 0 8px ${color}` }} />{current.name}
    </span>
  );
}

/** Persistent strip under the top bar for protected, read-only and frozen environments. */
export function EnvBanner() {
  const { managed, current } = useEnvironment();
  if (!managed || !current || !(current.protected || current.read_only || current.deploy_freeze)) return null;
  const color = envColorVar(current.color);
  const style: CSSProperties = {
    background: `linear-gradient(90deg, color-mix(in srgb, ${color} 20%, var(--shell)), color-mix(in srgb, ${color} 7%, var(--shell)) 60%, var(--shell))`,
    boxShadow: `inset 0 -1px 0 color-mix(in srgb, ${color} 45%, transparent)`,
  };
  return (
    <div role="status" style={style} className="flex h-7 shrink-0 items-center gap-3 overflow-hidden whitespace-nowrap px-4 text-[12px]">
      <span className="flex items-center gap-2 font-semibold uppercase tracking-wide" style={{ color }}>
        <span aria-hidden className="size-1.5 rounded-full" style={{ background: color, boxShadow: `0 0 8px ${color}` }} />{current.name}
      </span>
      {current.protected && <span className="flex items-center gap-1 font-semibold text-[var(--text)]"><ShieldAlert size={14} style={{ color }} />Protected environment</span>}
      {current.read_only && <Badge tone="warn" icon={<Lock />}>Read-only</Badge>}
      {current.deploy_freeze && <Badge tone="info" icon={<Snowflake />}>Deploy freeze</Badge>}
      {current.require_confirm && <span className="truncate text-[var(--muted)]">Changes ask you to type the environment name</span>}
    </div>
  );
}
