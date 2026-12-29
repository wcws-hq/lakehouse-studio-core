// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import SearchPage from "@/components/ai/agents/search/SearchPage";

export default function Page() {
  return <Suspense><SearchPage /></Suspense>;
}
