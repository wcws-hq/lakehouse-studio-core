// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import InstallFlow from "@/components/apps/InstallFlow";

export default function Install() {
  return (
    <Suspense fallback={null}>
      <InstallFlow />
    </Suspense>
  );
}
