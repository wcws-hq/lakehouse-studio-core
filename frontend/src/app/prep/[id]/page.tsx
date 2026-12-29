// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import PrepEditor from "@/components/prep/PrepEditor";

export default function PrepFlowPage() {
  return (
    <Suspense fallback={<div className="p-6 text-[var(--muted)]">Loading flow...</div>}>
      <PrepEditor />
    </Suspense>
  );
}
