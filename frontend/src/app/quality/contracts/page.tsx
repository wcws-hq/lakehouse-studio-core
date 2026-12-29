// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import ContractsPage from "@/components/quality/contracts/ContractsPage";

export default function Page() {
  return (
    <Suspense fallback={<div className="text-[var(--muted)]">Loading...</div>}>
      <ContractsPage />
    </Suspense>
  );
}
