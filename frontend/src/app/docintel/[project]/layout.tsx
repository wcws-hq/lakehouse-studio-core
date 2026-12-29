// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams } from "next/navigation";
import type { ReactNode } from "react";
import { ProjectShell } from "@/components/docintel/ProjectShell";

export default function ProjectLayout({ children }: { children: ReactNode }) {
  const { project } = useParams<{ project: string }>();
  return <ProjectShell projectId={decodeURIComponent(project)}>{children}</ProjectShell>;
}
