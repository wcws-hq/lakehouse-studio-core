// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import IssueDetailPage from "@/components/ops/diagnostics/IssueDetailPage";

export const metadata = { title: "Issue | Diagnostics | Lakehouse Studio" };

export default function Page() {
  return <Suspense><IssueDetailPage /></Suspense>;
}
