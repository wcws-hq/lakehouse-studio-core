// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { DocumentViewerPage } from "@/components/docintel/viewer/DocumentViewerPage";

export default function DocumentPage() {
  return (
    <Suspense fallback={null}>
      <DocumentViewerPage />
    </Suspense>
  );
}
