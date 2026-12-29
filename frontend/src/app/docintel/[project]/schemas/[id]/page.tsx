// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { SchemaEditorPage } from "@/components/docintel/schemas/SchemaEditorPage";

export default function SchemaPage() {
  return (
    <Suspense fallback={null}>
      <SchemaEditorPage />
    </Suspense>
  );
}
