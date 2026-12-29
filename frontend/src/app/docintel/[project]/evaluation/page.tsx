// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { EvaluationHome } from "@/components/docintel/evaluation/EvaluationHome";

export default function EvaluationPage() {
  return (
    <Suspense fallback={null}>
      <EvaluationHome />
    </Suspense>
  );
}
