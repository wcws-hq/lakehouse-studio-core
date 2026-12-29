// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import { ServingList } from "@/components/ml/serving/ServingList";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <ServingList />
    </Suspense>
  );
}
