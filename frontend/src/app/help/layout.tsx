// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { HelpShell } from "@/components/help/HelpShell";

export default function HelpLayout({ children }: { children: React.ReactNode }) {
  return <Suspense fallback={null}><HelpShell>{children}</HelpShell></Suspense>;
}
