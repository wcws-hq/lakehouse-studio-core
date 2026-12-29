// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import SetDetail from "@/components/ai/agents/evals/SetDetail";

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <Suspense><SetDetail id={decodeURIComponent(id)} /></Suspense>;
}
