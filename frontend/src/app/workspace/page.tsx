// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import WorkspaceBrowser from "@/components/workspace/WorkspaceBrowser";

export default function WorkspacePage() {
  return (
    <Suspense>
      <WorkspaceBrowser />
    </Suspense>
  );
}
