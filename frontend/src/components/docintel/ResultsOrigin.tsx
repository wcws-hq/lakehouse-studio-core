// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { ScanText } from "lucide-react";
import { Badge, Tooltip } from "@/components/shell";
import { useFetch } from "./api";
import type { Page, ProjectRecord } from "./types";

/**
 * For a catalog table that is the results table of a Document Intelligence project: a badge that opens that project. Renders nothing for any
 * other table, and for a person who cannot see Document Intelligence.
 */
export default function ResultsOrigin({ fqn }: { fqn: string }) {
  const projects = useFetch<Page<ProjectRecord>>("/api/docintel/projects");
  const project = projects.data?.items.find((p) => p.results_table === fqn || p.results_table === fqn.replace(/_latest$/, ""));
  if (!project) return null;
  return (
    <Tooltip label={`Rows written by the Document Intelligence project ${project.name}`}>
      <Link href={`/docintel/${encodeURIComponent(project.id)}`} className="inline-flex" aria-label={`Open the Document Intelligence project ${project.name}`}>
        <Badge tone="violet" icon={<ScanText />}>Document Intelligence: {project.name}</Badge>
      </Link>
    </Tooltip>
  );
}
