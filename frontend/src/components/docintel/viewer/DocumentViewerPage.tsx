// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { useProjectCtx } from "../ProjectShell";
import { DocumentViewer } from "./DocumentViewer";

/**
 * `/docintel/[project]/documents/[doc]`: one document with its pages, boxes and results. `?run=<id>` opens the results of that run (links from
 * batches and evaluation runs use it); choosing another run in the page keeps the address in step.
 */
export function DocumentViewerPage() {
  const { doc } = useParams<{ doc: string }>();
  const { project } = useProjectCtx();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const id = decodeURIComponent(doc);

  const changeRun = (runId: string | null) => {
    const q = new URLSearchParams(params.toString());
    if (runId) q.set("run", runId);
    else q.delete("run");
    const query = q.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  };

  return <DocumentViewer key={id} documentId={id} projectId={project.id} runId={params.get("run")} mode="page" onRunChange={changeRun} />;
}
