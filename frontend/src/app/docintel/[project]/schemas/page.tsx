// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { SchemasList } from "@/components/docintel/schemas/SchemasList";

export default function SchemasPage() {
  return (
    <Suspense fallback={null}>
      <SchemasList />
    </Suspense>
  );
}
