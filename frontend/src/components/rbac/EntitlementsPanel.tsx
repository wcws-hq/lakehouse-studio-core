// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BadgeCheck } from "lucide-react";
import Link from "next/link";
import { Badge, EmptyState, Table, type Column } from "@/components/shell";
import { Section } from "@/components/admin/SettingsShell";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { RiskBadge } from "./RiskBadge";
import type { EntitlementOverview } from "./types";

const HREF = "/settings/workspace/identity-and-access";
const SHOWN = 4;

/** The four entitlements: the permissions each is made of, the roles that already include it whole, and who holds an explicit grant of it in this workspace. */
export function EntitlementsPanel() {
  const data = useFetch<EntitlementOverview[]>("/api/rbac/entitlements");
  const columns: Column<EntitlementOverview>[] = [
    { key: "name", header: "Entitlement", width: "24%", cell: (e) => <span className="block min-w-0"><span className="block truncate font-medium" title={e.label}>{e.label}</span><span className="mono block truncate text-[11px] text-[var(--muted)]">{e.name}</span></span> },
    { key: "risk", header: "Risk", width: "110px", cell: (e) => <RiskBadge risk={e.risk} /> },
    { key: "perms", header: "Permissions it grants", className: "whitespace-normal!", cell: (e) => <span className="flex flex-wrap gap-1">{e.permissions.map((p) => <Badge key={p}>{p}</Badge>)}</span> },
    { key: "roles", header: "Roles that include it", className: "whitespace-normal!", cell: (e) => (e.roles.length === 0 ? <span className="text-[var(--muted)]">No role</span> : <span className="flex flex-wrap gap-1">{e.roles.map((r) => <Badge key={r} tone="info">{r}</Badge>)}</span>) },
    { key: "explicit", header: "Granted directly to", width: "24%", className: "whitespace-normal!", cell: (e) => (e.explicit.length === 0 ? <span className="text-[var(--muted)]">Nobody</span> : (
      <span className="flex flex-wrap gap-1">
        {e.explicit.slice(0, SHOWN).map((x) => <Link key={x.id} href={`${HREF}/${x.kind === "group" ? "groups" : "users"}/${x.id}`}><Badge tone={x.kind === "group" ? "violet" : "neutral"}>{x.name}</Badge></Link>)}
        {e.explicit.length > SHOWN && <Badge>+{e.explicit.length - SHOWN} more</Badge>}
      </span>
    )) },
  ];
  return (
    <Section bare title="Entitlements" icon={<BadgeCheck />} hue="emerald"
      description="Databricks entitlements are named sets of permissions. A person, service principal or group holds one when their roles and grants together cover all of it. Grant one on the person, service principal or group page, or through SCIM. Removing it takes away only what it granted.">
      {data.error ? <ErrorBanner onRetry={data.reload}>{data.error}</ErrorBanner> : (
        <Table columns={columns} rows={data.data ?? []} rowKey={(e) => e.name} density="dense" minWidth={900} loading={!data.data}
          empty={<EmptyState art="list" title="No entitlements" description="This workspace defines no entitlements." />} />
      )}
    </Section>
  );
}
