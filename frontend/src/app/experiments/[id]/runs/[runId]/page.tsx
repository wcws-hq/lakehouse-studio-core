// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import { RunDetail } from "@/components/ml/experiments/RunDetail";

export default function RunDetailPage() {
  return (
    <Suspense fallback={<div className="p-6 text-[var(--muted)]">Loading...</div>}>
      <RunDetail />
    </Suspense>
  );
}
