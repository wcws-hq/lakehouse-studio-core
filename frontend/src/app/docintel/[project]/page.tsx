// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { ProjectOverview } from "@/components/docintel/overview/ProjectOverview";

export default function ProjectOverviewPage() {
  return (
    <Suspense fallback={null}>
      <ProjectOverview />
    </Suspense>
  );
}
