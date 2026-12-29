// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { ReviewHome } from "@/components/docintel/review/ReviewHome";

export default function ReviewPage() {
  return (
    <Suspense fallback={null}>
      <ReviewHome />
    </Suspense>
  );
}
