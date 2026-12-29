// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { TriangleAlert } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { StatusPanel } from "@/components/auth/StatusPanel";
import { diag } from "@/lib/diagnostics";
import { ErrorReference } from "./ErrorReference";
import { ReportDialog } from "./ReportDialog";

/**
 * The page of a route segment that failed while rendering (the body of every `error.tsx`). The app around it (top bar, sidebar) is still there.
 * The failure is captured as a `boundary` event named after `area` and the Next digest; the person gets a reference to quote and can report the problem.
 */
export function RouteError({ error, retry, area }: { error: Error & { digest?: string }; retry: () => void; area: string }) {
  const [reporting, setReporting] = useState(false);
  const [traceId] = useState(() => diag.traceId());
  useEffect(() => { diag.boundary(error, `route:${area}`, error.digest); }, [error, area]);
  return (
    <StatusPanel icon={<TriangleAlert size={22} />} tone="err" title="Something went wrong"
      actions={<>
        <Button variant="primary" onClick={() => retry()} className="ls-auth-press h-10! rounded-lg! px-5">Try again</Button>
        <Button onClick={() => setReporting(true)} className="ls-auth-press h-10! rounded-lg! px-5">Report a problem</Button>
        <Button href="/" className="ls-auth-press h-10! rounded-lg! px-5">Go to Home</Button>
      </>}>
      This page could not be shown. Your work elsewhere is not affected.
      <ErrorReference digest={error.digest} traceId={traceId} />
      {reporting && <ReportDialog onClose={() => setReporting(false)} />}
    </StatusPanel>
  );
}
