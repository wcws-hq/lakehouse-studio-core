// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import { Loading } from "@/components/catalog/ui";
import SharingPage from "@/components/sharing/SharingPage";

export default function Page() {
  return <Suspense fallback={<Loading />}><SharingPage /></Suspense>;
}
