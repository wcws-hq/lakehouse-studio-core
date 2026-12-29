// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { SuitesOverview } from "@/components/quality/suites/SuitesOverview";

export default function QualityChecksPage() {
  return (
    <Suspense fallback={null}>
      <SuitesOverview />
    </Suspense>
  );
}
