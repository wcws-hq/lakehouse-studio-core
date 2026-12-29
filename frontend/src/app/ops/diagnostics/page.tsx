// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import DiagnosticsPage from "@/components/ops/diagnostics/DiagnosticsPage";

export const metadata = { title: "Diagnostics | Lakehouse Studio" };

export default function Page() {
  return <Suspense><DiagnosticsPage /></Suspense>;
}
