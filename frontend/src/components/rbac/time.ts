// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [["year", 31536000], ["month", 2592000], ["day", 86400], ["hour", 3600], ["minute", 60]];
const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

/** "in 3 days", "2 hours ago": the nearest whole unit between `iso` and now. */
export function relativeTime(iso: string | null | undefined): string {
  if (!iso) return "never";
  const seconds = (new Date(iso).getTime() - Date.now()) / 1000;
  for (const [unit, size] of UNITS) if (Math.abs(seconds) >= size) return rtf.format(Math.round(seconds / size), unit);
  return "just now";
}

/** The scope of an assignment in words; an access-list entry in the review report reaches one object (`kind:id`). */
export function scopeLabel(scopeType: string, scopeId: string, workspaces: { slug: string; name: string }[] = []): string {
  if (!scopeId) return "No assignment";
  if (scopeType === "account") return "Account (all workspaces)";
  if (scopeType === "object") return `Object ${scopeId}`;
  return `Workspace ${workspaces.find((w) => w.slug === scopeId)?.name ?? scopeId}`;
}
