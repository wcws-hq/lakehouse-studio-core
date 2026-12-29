// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import AgentPage from "@/components/ai/agents/agent/AgentPage";

export default function NewAgent() {
  return <Suspense><AgentPage name={null} /></Suspense>;
}
