// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import AppDetail from "@/components/apps/AppDetail";
import { Page, Skeleton } from "@/components/shell";

export default function AppPage() {
  return (
    <Suspense fallback={<Page><Skeleton className="h-10 w-64" /></Page>}>
      <AppDetail />
    </Suspense>
  );
}
