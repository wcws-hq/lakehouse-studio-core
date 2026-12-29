// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { FreshOnReturn } from "@/components/freshOnReturn";
import PipelineDetailPage from "@/components/ingestion/PipelineDetail";

export default function EditPipelinePage() {
  return <FreshOnReturn><PipelineDetailPage edit /></FreshOnReturn>;
}
