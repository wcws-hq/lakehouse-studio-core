// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import { ProjectSettingsPage } from "@/components/docintel/settings/ProjectSettingsPage";

export default function ProjectSettingsRoute() {
  return (
    <Suspense fallback={null}>
      <ProjectSettingsPage />
    </Suspense>
  );
}
