// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { TaxonomyEditorPage } from "@/components/docintel/taxonomies/TaxonomyEditorPage";

export default function TaxonomyPage() {
  return (
    <Suspense fallback={null}>
      <TaxonomyEditorPage />
    </Suspense>
  );
}
