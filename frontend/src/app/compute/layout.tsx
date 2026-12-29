// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import ComputeShell from "@/components/compute/ComputeShell";

export default function ComputeLayout({ children }: { children: ReactNode }) {
  return <ComputeShell>{children}</ComputeShell>;
}
