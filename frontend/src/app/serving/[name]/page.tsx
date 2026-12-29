// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import { EndpointDetail } from "@/components/ml/serving/EndpointDetail";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <EndpointDetail />
    </Suspense>
  );
}
