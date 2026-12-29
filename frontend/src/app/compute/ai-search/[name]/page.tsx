// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import IndexDetail from "@/components/ai/agents/search/IndexDetail";

export default async function Page({ params }: { params: Promise<{ name: string }> }) {
  const { name } = await params;
  return <Suspense><IndexDetail name={decodeURIComponent(name)} /></Suspense>;
}
