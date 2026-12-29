// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import { JobDetail } from "@/components/jobs/JobDetail";
import { DetailSkeleton } from "@/components/jobs/ui";

export default function JobPage() {
  return (
    <Suspense fallback={<DetailSkeleton />}>
      <JobDetail />
    </Suspense>
  );
}
