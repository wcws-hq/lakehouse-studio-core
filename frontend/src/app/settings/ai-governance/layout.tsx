// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import AiGovernanceShell from "@/components/ai-governance/AiGovernanceShell";

export default function AiGovernanceLayout({ children }: { children: ReactNode }) {
  return <AiGovernanceShell>{children}</AiGovernanceShell>;
}
