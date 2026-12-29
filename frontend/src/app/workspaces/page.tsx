// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import WorkspacePicker from "@/components/workspaces/WorkspacePicker";

export default function Page() {
  return <Suspense fallback={null}><WorkspacePicker /></Suspense>;
}
