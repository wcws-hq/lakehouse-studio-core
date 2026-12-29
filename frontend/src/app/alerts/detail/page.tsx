// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import AlertDetail from "@/components/sql/AlertDetail";

export default function AlertPage() {
  return (
    <Suspense>
      <AlertDetail />
    </Suspense>
  );
}
