// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { DocumentsInbox } from "@/components/docintel/documents/DocumentsInbox";

export default function DocumentsPage() {
  return (
    <Suspense fallback={null}>
      <DocumentsInbox />
    </Suspense>
  );
}
