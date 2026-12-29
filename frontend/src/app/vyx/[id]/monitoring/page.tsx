// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import SpacePage from "@/components/ai/vyx/SpacePage";

export default async function VyxMonitoring({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <SpacePage id={id} tab="monitor" />;
}
