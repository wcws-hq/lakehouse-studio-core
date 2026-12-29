// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import AgentPage from "@/components/ai/agents/agent/AgentPage";

export default async function Agent({ params }: { params: Promise<{ name: string }> }) {
  const { name } = await params;
  const decoded = decodeURIComponent(name);
  return <Suspense><AgentPage key={decoded} name={decoded} /></Suspense>;
}
