// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Hammer } from "lucide-react";
import { CopyBlock, useFetch } from "@/components/admin/ui";
import { Skeleton } from "@/components/shell";
import type { DbtProfiles } from "../types";
import { Card, Notice } from "./shared";

/** Mount with a key that changes when the worker is set up again so the profiles refetch. */
export default function DbtTargetsCard({ hostId }: { hostId: string }) {
  const profiles = useFetch<DbtProfiles>(`/api/remote/hosts/${hostId}/dbt-profiles`);
  return (
    <Card title="dbt targets" icon={<Hammer />} hue="amber">
      <p className="text-[var(--muted)]">dbt profiles for the databases installed on this host. Jobs that run dbt on this host write their own profile there automatically.</p>
      {profiles.error && <Notice tone="err">{profiles.error}</Notice>}
      {profiles.data?.profiles.length === 0 && <p className="text-[var(--muted)]">No dbt targets are available yet.</p>}
      {profiles.data?.profiles.map((p) => (
        <div key={p.id} className="space-y-2">
          <h3 className="font-semibold">{p.label}</h3>
          <CopyBlock text={p.yaml} label={`Copy ${p.label} profile`} />
          {p.note && <p className="text-xs text-[var(--muted)]">{p.note}</p>}
        </div>
      ))}
      {!profiles.data && !profiles.error && <div role="status" aria-label="Loading" className="space-y-2"><Skeleton className="h-3 w-2/3" /><Skeleton className="h-16 w-full" /></div>}
    </Card>
  );
}
