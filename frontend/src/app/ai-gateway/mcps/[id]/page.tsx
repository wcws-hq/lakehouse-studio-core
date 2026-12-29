// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import McpDetail from "@/components/ai/agents/mcp/McpDetail";

export default async function McpServerPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <Suspense><McpDetail id={decodeURIComponent(id)} /></Suspense>;
}
