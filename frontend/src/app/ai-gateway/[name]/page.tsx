// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import EndpointDetail from "@/components/ai/gateway/EndpointDetail";

export default async function Endpoint({ params }: { params: Promise<{ name: string }> }) {
  const { name } = await params;
  return <Suspense><EndpointDetail name={decodeURIComponent(name)} /></Suspense>;
}
