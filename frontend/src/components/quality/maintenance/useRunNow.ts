// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { toast } from "@/components/shell";
import { send } from "../shared";
import { LABEL, policyUrl, runSummary, type Operation, type Run } from "./api";

/** Starts an operation now (`POST .../run`) and reports what the recorded run says. `busy` names the running operation as `fqn:operation:dry`. */
export function useRunNow(onDone: () => void) {
  const [busy, setBusy] = useState<string | null>(null);

  async function run(fqn: string, engine: string | null, operation: Operation, dryRun = false) {
    setBusy(`${fqn}:${operation}:${dryRun}`);
    try {
      const r = await send<Run>("POST", `${policyUrl(fqn)}/run`, { operation, dry_run: dryRun, engine });
      const what = `${LABEL[operation]}${dryRun ? " dry run" : ""}`;
      if (r.status === "success") toast.success(`${what} finished: ${runSummary(r)}`);
      else if (r.status === "failed") toast.error(`${what} failed: ${r.error}`);
      else toast.warning(r.error ?? `${what} was skipped`);
    } catch (e) {
      toast.error(e); // an error the api helper already showed stays quiet
    } finally {
      setBusy(null);
      onDone();
    }
  }
  return { busy, run };
}
