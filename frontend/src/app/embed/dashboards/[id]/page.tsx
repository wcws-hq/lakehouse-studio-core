// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import DashboardView from "@/components/dashboards/DashboardView";

/** The published dashboard without workspace navigation: the address the Embed snippet frames (the one page other sites may frame, see next.config.ts). */
export default async function EmbeddedDashboardPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <DashboardView id={id} mode="embed" />;
}
