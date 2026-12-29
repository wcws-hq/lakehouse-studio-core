// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import DashboardView from "@/components/dashboards/DashboardView";

export default async function DashboardPublishedPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <DashboardView id={id} mode="view" />;
}
