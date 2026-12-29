// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import DiscoverPage from "@/components/discover/DiscoverPage";

export default function Page() {
  return <Suspense fallback={null}><DiscoverPage /></Suspense>;
}
