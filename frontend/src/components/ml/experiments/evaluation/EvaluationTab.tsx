// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Skeleton } from "@/components/shell";
import { useFetch } from "@/components/ml/ui";
import { RunColorContext, useRunColors } from "../charts/colors";
import { ErrorState } from "../parts";
import { enc, type RunRow, type RunsPage } from "../types";
import { EvaluationView } from "./EvaluationView";

const NO_RUNS: RunRow[] = [];

/** Evaluation tab: compares the latest runs of the experiment that logged evaluation tables. */
export function EvaluationTab({ experimentId }: { experimentId: string }) {
  const runs = useFetch<RunsPage>(`/api/experiments/${enc(experimentId)}/runs?limit=50`);
  const colors = useRunColors(runs.data?.items ?? NO_RUNS);
  if (runs.error) return <ErrorState title="Could not load runs" message={runs.error} onRetry={runs.reload} />;
  if (!runs.data) return <div role="status" aria-label="Loading runs" className="space-y-3 py-2"><Skeleton className="h-8 w-full max-w-[640px]" /><Skeleton className="h-56 w-full" /></div>;
  return (
    <RunColorContext.Provider value={colors}>
      <EvaluationView experimentId={experimentId} runs={runs.data.items} scoped={false} />
    </RunColorContext.Provider>
  );
}
