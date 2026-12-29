// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { ShieldEllipsis } from "lucide-react";
import Link from "next/link";
import { Badge, type BadgeTone } from "@/components/shell";
import { RISK_LABEL, RISK_TONE } from "./RiskBadge";
import type { RoleKind, RoleRef } from "./types";

export const ROLES_HREF = "/settings/workspace/identity-and-access/roles";
export const roleHref = (id: string) => `/settings/workspace/identity-and-access/roles/${id}`;

export const KIND_LABEL: Record<RoleKind, string> = { system: "System", preset: "Preset", custom: "Custom", migrated: "Migrated" };
export const KIND_TONE: Record<RoleKind, BadgeTone | "violet" | "cyan"> = { system: "violet", preset: "cyan", custom: "info", migrated: "neutral" };

/** Kind of a role (System, Preset, Custom, Migrated). */
export function KindBadge({ kind }: { kind: RoleKind }) {
  return <Badge tone={KIND_TONE[kind]}>{KIND_LABEL[kind]}</Badge>;
}

/** A role as a tinted chip: the tone follows its risk, the title says how risky it is. `linked` makes it open the role page. */
export function RoleBadge({ role, linked }: { role: RoleRef; linked?: boolean }) {
  const badge = (
    <Badge tone={role.risk ? RISK_TONE[role.risk] : "info"} icon={<ShieldEllipsis aria-hidden />}>
      <span title={role.risk ? `${role.name}: ${RISK_LABEL[role.risk]}` : role.name}>{role.name}</span>
    </Badge>
  );
  return linked ? <Link href={roleHref(role.id)} className="rounded-md hover:brightness-125">{badge}</Link> : badge;
}
