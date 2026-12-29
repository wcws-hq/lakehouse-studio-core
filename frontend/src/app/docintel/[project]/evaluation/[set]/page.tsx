// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { EvalSetPage } from "@/components/docintel/evaluation/EvalSetPage";

export default function EvaluationSetPage() {
  return (
    <Suspense fallback={null}>
      <EvalSetPage />
    </Suspense>
  );
}
