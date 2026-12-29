// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { TaxonomiesList } from "@/components/docintel/taxonomies/TaxonomiesList";

export default function TaxonomiesPage() {
  return (
    <Suspense fallback={null}>
      <TaxonomiesList />
    </Suspense>
  );
}
