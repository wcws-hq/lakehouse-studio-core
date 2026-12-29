// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import { ViewDetail } from "@/components/ml/features/ViewDetail";

export default function FeatureViewPage() {
  return (
    <Suspense fallback={null}>
      <ViewDetail />
    </Suspense>
  );
}
