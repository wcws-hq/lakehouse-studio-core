// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import ReposPage from "@/components/git/ReposPage";

export default function Page() {
  return (
    <Suspense>
      <ReposPage />
    </Suspense>
  );
}
