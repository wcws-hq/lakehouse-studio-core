// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { Play } from "lucide-react";
import { Button, EmptyState } from "@/components/shell";
import { LoadError, PaneSkeleton } from "../ui";
import { useViewer } from "./context";

/**
 * Shows `children` when the run being viewed has the part this tab is about (`present`), and otherwise says why not: still loading, the run could not
 * be read, nothing was run on the document yet, the run failed, or the run simply did not include this step.
 */
export function ResultGate({ what, hint, present, children }: { what: string; hint: string; present: boolean; children: ReactNode }) {
  const { run, runLoading, runError, reloadRun, openRerun } = useViewer();
  if (runLoading) return <PaneSkeleton rows={6} className="p-4" />;
  if (runError && !run) return <LoadError compact title="The run could not be loaded" message={runError} onRetry={reloadRun} />;
  if (!run) {
    return (
      <EmptyState compact art="data" title="Nothing was run on this document yet" description="Process it to extract fields, classify it and apply the decision policy."
        action={openRerun ? <Button variant="primary" icon={<Play />} onClick={openRerun}>Process now</Button> : undefined} />
    );
  }
  if (present) return <>{children}</>;
  if (run.status === "failed" || run.status === "cancelled") {
    return <EmptyState compact art="data" title={run.status === "failed" ? "This run failed" : "This run was canceled"} description={run.error ? `${run.error.code ? `${run.error.code}: ` : ""}${run.error.message ?? "No further detail was recorded."}` : "No result was recorded."} />;
  }
  if (run.status === "queued" || run.status === "running") return <EmptyState compact art="data" title="This run is still in progress" description="The results appear here when it finishes." />;
  return <EmptyState compact art="data" title={`This run has no ${what}`} description={hint} />;
}
