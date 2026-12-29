// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import { FeatureStore } from "@/components/ml/features/FeatureStore";

export default function FeaturesPage() {
  return (
    <Suspense fallback={null}>
      <FeatureStore />
    </Suspense>
  );
}
