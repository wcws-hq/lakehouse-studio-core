// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { EvalRunPage } from "@/components/docintel/evaluation/EvalRunPage";

export default function EvaluationRunPage() {
  return (
    <Suspense fallback={null}>
      <EvalRunPage />
    </Suspense>
  );
}
