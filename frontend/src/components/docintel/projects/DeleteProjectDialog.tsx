// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { toast } from "@/components/shell";
import { TypedConfirmDialog } from "@/components/env/TypedConfirmDialog";
import { send } from "../api";
import type { ProjectRecord } from "../types";

/** Deleting a project removes its documents, results, schemas, taxonomies, policies, queues and evaluation sets, so the name must be typed. */
export function DeleteProjectDialog({ project, onClose, onDeleted }: { project: ProjectRecord; onClose: () => void; onDeleted: () => void }) {
  const docs = project.counts.documents ?? 0;
  return (
    <TypedConfirmDialog title={`Delete ${project.name}`} danger expected={project.name} label="project name" confirmLabel="Delete project"
      body={<>This permanently deletes the project with its {docs.toLocaleString()} {docs === 1 ? "document" : "documents"}, results, schemas, taxonomies, policies, review queues and evaluation sets. This cannot be undone.</>}
      onClose={onClose}
      onConfirm={async () => {
        await send("DELETE", `/api/docintel/projects/${encodeURIComponent(project.id)}?confirm=${encodeURIComponent(project.name)}`);
        toast.success(`Deleted ${project.name}`);
        onDeleted();
      }} />
  );
}
