// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import SkillEditor from "@/components/ai/agents/skills/SkillEditor";

export default async function SkillPage({ params }: { params: Promise<{ name: string }> }) {
  const { name } = await params;
  return <Suspense><SkillEditor name={decodeURIComponent(name)} /></Suspense>;
}
