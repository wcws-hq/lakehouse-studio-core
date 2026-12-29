// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import AlertsPage from "@/components/sql/AlertsPage";

export default function Alerts() {
  return (
    <Suspense>
      <AlertsPage />
    </Suspense>
  );
}
