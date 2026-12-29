// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import SqlEditorLoader from "@/components/sql/SqlEditorLoader";

export default function SqlPage() {
  return (
    <Suspense>
      <SqlEditorLoader />
    </Suspense>
  );
}
