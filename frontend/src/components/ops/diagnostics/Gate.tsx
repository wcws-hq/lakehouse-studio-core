// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bug } from "lucide-react";
import type { ReactNode } from "react";
import { Button, EmptyState, Page, PageHeader, SkeletonText } from "@/components/shell";
import { DIAG_HREF, useDiagAccess, type DiagAccess } from "./api";

const NEEDS = {
  read: { key: "diagnostics.read", what: "errors, requests and traces recorded by this server" },
  users: { key: "diagnostics.users.read", what: "what an individual person did in the app" },
} as const;

/**
 * Holds a diagnostics page until the caller's permissions are known and shows the no-access state when the needed one is missing.
 * `need` is "read" (R) for every page, or "users" (U) for the per-person pages.
 */
export function DiagGate({ need, children }: { need: keyof typeof NEEDS; children: (access: DiagAccess) => ReactNode }) {
  const access = useDiagAccess();
  if (access.loading) return <Page><SkeletonText lines={4} /></Page>;
  if (access.error) {
    return (
      <Page>
        <EmptyState title="Could not check your permissions" description={access.error} action={<Button onClick={() => window.location.reload()}>Reload</Button>} />
      </Page>
    );
  }
  const n = NEEDS[need];
  const allowed = access.read && (need === "read" || access.users);
  if (!allowed) {
    return (
      <Page>
        <PageHeader icon={<Bug />} iconHue="rose" title="Diagnostics" breadcrumb={[{ label: "Operations", href: "/ops" }, { label: "Diagnostics" }]} />
        <EmptyState title={`You need the ${n.key} permission`} description={`Diagnostics shows ${n.what}, so it is limited to roles that hold ${n.key}. Ask a workspace admin to add it to your role.`}
          action={need === "users" && access.read ? <Button href={DIAG_HREF}>Back to Diagnostics</Button> : undefined} />
      </Page>
    );
  }
  return <>{children(access)}</>;
}
