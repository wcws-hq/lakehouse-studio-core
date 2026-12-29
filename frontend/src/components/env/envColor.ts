// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { BadgeTone, Hue } from "@/components/shell";
import type { EnvColor, EnvStatus } from "./types";

export const ENV_COLORS: { id: EnvColor; label: string; css: string }[] = [
  { id: "red", label: "Red", css: "var(--err)" },
  { id: "amber", label: "Amber", css: "var(--warn)" },
  { id: "green", label: "Green", css: "var(--ok)" },
  { id: "blue", label: "Blue", css: "var(--info)" },
  { id: "accent", label: "Violet", css: "var(--accent-2)" },
  { id: "gray", label: "Gray", css: "var(--muted)" },
];

/** CSS color expression (a theme variable) for an environment color tag. */
export function envColorVar(color: EnvColor): string {
  return ENV_COLORS.find((c) => c.id === color)?.css ?? "var(--muted)";
}

/** Production is the environment whose slug is `prod` or `production`. Every other environment (development, test, staging, your own) is shown as "not production". */
export function isProductionEnv(slug: string): boolean {
  return slug === "prod" || slug === "production";
}

/** Accent hue that matches an environment color tag, for icon tiles. */
export function envHue(color: EnvColor): Hue {
  return ({ red: "rose", amber: "amber", green: "emerald", blue: "blue", accent: "violet", gray: "blue" } as const)[color] ?? "blue";
}

export const STATUS_TONE: Record<EnvStatus, BadgeTone> = { running: "ok", starting: "warn", stopped: "neutral", error: "err" };
export const STATUS_LABEL: Record<EnvStatus, string> = { running: "Running", starting: "Starting", stopped: "Stopped", error: "Error" };

const SLUG_RE = /^[a-z][a-z0-9-]{1,30}$/;
/** Slugs that would collide with fixed routes under /settings/environments. */
const RESERVED_SLUGS = ["promote"];

export function slugify(name: string): string {
  const s = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^[^a-z]+/, "").replace(/-+$/, "").slice(0, 31).replace(/-+$/, "");
  return s;
}

/** Returns a message when `slug` is unusable, or null. */
export function slugProblem(slug: string, taken: string[]): string | null {
  if (!SLUG_RE.test(slug)) return "Use 2 to 31 characters: lowercase letters, digits and dashes, starting with a letter.";
  if (RESERVED_SLUGS.includes(slug)) return `"${slug}" is reserved.`;
  if (taken.includes(slug)) return "An environment with this slug already exists.";
  return null;
}
