// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import LakebaseShell from "@/components/lakebase/LakebaseShell";

export default function Layout({ children }: { children: ReactNode }) {
  return <LakebaseShell>{children}</LakebaseShell>;
}
