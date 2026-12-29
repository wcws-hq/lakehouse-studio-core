// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import AnomaliesPage from "@/components/quality/anomalies/AnomaliesPage";

export default function Page() {
  return (
    <Suspense fallback={<div className="text-[var(--muted)]">Loading...</div>}>
      <AnomaliesPage />
    </Suspense>
  );
}
