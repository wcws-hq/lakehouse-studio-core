// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { Layers } from "lucide-react";
import { Page } from "@/components/admin/SettingsShell";
import { EmptyState, IconTile, Skeleton } from "@/components/shell";
import { useEnvironment } from "@/components/env/envStore";

/** Renders `children` only when the API is run through the launcher; otherwise explains why there are no environments. */
export function EnvGate({ title, children }: { title: string; children: ReactNode }) {
  const { loading, managed, error } = useEnvironment();
  if (loading) {
    return (
      <Page title={title} icon={<Layers />} iconHue="amber">
        <div role="status" aria-label="Loading" className="flex flex-col gap-3">
          <Skeleton className="h-8 w-72" />
          {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-10 w-full" />)}
        </div>
      </Page>
    );
  }
  if (!managed) {
    return (
      <Page title={title} icon={<Layers />} iconHue="amber">
        <EmptyState icon={<IconTile icon={<Layers />} hue="amber" size="lg" glow />} title="Environments are not available"
          description={error ?? "This API is running without the launcher. Start it through the launcher to create and manage environments."} />
      </Page>
    );
  }
  return <>{children}</>;
}
