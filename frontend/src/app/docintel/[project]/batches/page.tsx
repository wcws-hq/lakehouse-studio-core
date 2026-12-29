// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { BatchesHome } from "@/components/docintel/batches/BatchesHome";

export default function BatchesPage() {
  return (
    <Suspense fallback={null}>
      <BatchesHome />
    </Suspense>
  );
}
