// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { PoliciesList } from "@/components/docintel/policies/PoliciesList";

export default function PoliciesPage() {
  return (
    <Suspense fallback={null}>
      <PoliciesList />
    </Suspense>
  );
}
