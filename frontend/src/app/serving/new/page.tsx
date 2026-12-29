// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { EndpointForm } from "@/components/ml/serving/EndpointForm";

function Create() {
  const search = useSearchParams();
  return <EndpointForm preselect={{ model: search.get("model") ?? undefined, version: search.get("version") ?? undefined, alias: search.get("alias") ?? undefined }} />;
}

export default function Page() {
  return (
    <Suspense fallback={null}>
      <Create />
    </Suspense>
  );
}
