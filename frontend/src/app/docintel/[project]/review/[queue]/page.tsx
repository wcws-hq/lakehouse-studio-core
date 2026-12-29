// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { QueuePage } from "@/components/docintel/review/QueuePage";

export default function ReviewQueuePage() {
  return (
    <Suspense fallback={null}>
      <QueuePage />
    </Suspense>
  );
}
