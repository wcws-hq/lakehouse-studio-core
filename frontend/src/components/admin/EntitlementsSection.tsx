// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BadgeCheck } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { useRegistry } from "@/components/rbac/useRbac";
import { Badge, toast } from "@/components/shell";
import { Section, SectionSkeleton, SettingRow } from "./SettingsShell";
import type { Entitlement } from "./types";
import { ErrorBanner, Toggle } from "./ui";

/** Where an entitlement a person cannot switch off themselves comes from, as a short phrase: the role, the group or being the owner. */
export function viaText(e: Entitlement): string {
  const parts: string[] = [];
  for (const s of e.sources) {
    if (s.kind === "owner") parts.push("being the workspace owner");
    else if (s.kind === "group") parts.push(`the group ${s.via.join(" > ")}`);
    else if (s.kind === "role") parts.push(`the role ${[...new Set(s.roles.map((r) => r.role + (r.via.length ? ` through ${r.via.join(" > ")}` : "")))].join(", ")}`);
  }
  return parts.join(" and ");
}

/**
 * The four Databricks entitlements as switches. One is on when the holder's permissions cover its bundle, whatever gave them. A switch that a role, a group or the owner
 * standing keeps on is locked and says where it comes from: that is changed on the role or group. Switching one on or off sends the whole wanted list to the person,
 * service principal or group (`entitlements` of PATCH /api/settings/<path>/<id>), which stores only explicit grants.
 */
export function EntitlementsSection({ path, id, held, canEdit, onSaved, subject }: {
  path: "users" | "service-principals" | "groups"; id: string; held: Entitlement[]; canEdit: boolean; onSaved: () => void; subject: string;
}) {
  const registry = useRegistry();
  const [busy, setBusy] = useState<string | null>(null);

  async function set(name: string, on: boolean) {
    const names = new Set(held.map((h) => h.name));
    if (on) names.add(name); else names.delete(name);
    setBusy(name);
    try {
      await api(`/api/settings/${path}/${id}`, { method: "PATCH", body: JSON.stringify({ entitlements: [...names] }) });
      toast.success(`${registry.data?.entitlements.find((x) => x.name === name)?.label ?? name} ${on ? "granted" : "removed"}`);
      onSaved();
    } catch { /* toasted by the api helper */ } finally { setBusy(null); }
  }

  return (
    <Section title="Entitlements" icon={<BadgeCheck />} hue="emerald"
      description={`What ${subject} may do in this workspace beyond the roles. Each entitlement is a named set of permissions. It stays on while a role or group gives the same permissions.`}>
      {registry.error && <div className="py-4"><ErrorBanner>{registry.error}</ErrorBanner></div>}
      {!registry.data && !registry.error && <SectionSkeleton rows={4} inside />}
      {registry.data?.entitlements.map((def) => {
        const mine = held.find((h) => h.name === def.name);
        const locked = !!mine && mine.inherited && !mine.direct;
        return (
          <SettingRow key={def.name} title={def.label}
            description={def.description}
            hint={<div className="mt-1 flex flex-wrap items-center gap-1.5">
              <span className="mono text-[11px] text-[var(--muted)]">{def.name}</span>
              {def.permissions.map((x) => <Badge key={x}>{x}</Badge>)}
              {mine && mine.inherited && <span className="text-[12px] text-[var(--muted)]">{mine.direct ? "Also through " : "Through "}{viaText(mine)}</span>}
            </div>}>
            <Toggle checked={!!mine} label={`${def.label} for ${subject}`} disabled={!canEdit || locked || busy !== null} onChange={(on) => void set(def.name, on)} />
          </SettingRow>
        );
      })}
      {!canEdit && registry.data && <p className="pb-4 text-[12px] text-[var(--muted)]">Only people who manage identity can change entitlements.</p>}
    </Section>
  );
}
