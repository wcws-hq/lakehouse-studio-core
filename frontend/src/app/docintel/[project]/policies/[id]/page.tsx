// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { PolicyEditorPage } from "@/components/docintel/policies/PolicyEditorPage";

export default function PolicyPage() {
  return (
    <Suspense fallback={null}>
      <PolicyEditorPage />
    </Suspense>
  );
}
