// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { BatchDetail } from "@/components/docintel/batches/BatchDetail";

export default function BatchDetailPage() {
  return (
    <Suspense fallback={null}>
      <BatchDetail />
    </Suspense>
  );
}
