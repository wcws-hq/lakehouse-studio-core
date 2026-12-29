// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { api } from "@/app/lib";
import { errorMessage } from "@/components/workspace/ui";
import { datasetParams, allFilters, type ParamValue } from "./filters";
import type { DataResult, DataStates, Definition, FilterValues } from "./types";

/** Datasets some widget on the shown pages needs: visualization sources and the sources of field-bound filters. */
function neededDatasets(def: Definition, pageIds: string[], all: boolean): Set<string> {
  const ids = new Set<string>();
  if (all) return new Set(def.datasets.map((d) => d.id));
  const widgets = [...def.global_filters, ...def.pages.filter((p) => pageIds.includes(p.id)).flatMap((p) => p.widgets)];
  for (const w of widgets) {
    if (w.type === "visualization" && w.dataset_id) ids.add(w.dataset_id);
    if (w.type === "filter") for (const b of w.filter?.bindings ?? []) ids.add(b.dataset_id);
  }
  return ids;
}

type Job = { id: string; sql: string; catalog: string; schema: string; params: Record<string, ParamValue> };

/**
 * Runs every needed dataset and re-runs when its SQL, its parameter values or `refreshKey` change.
 * "edit" mode runs the draft SQL ad hoc; "view" mode runs the stored published datasets.
 * Field-bound filters are applied to the rows by the caller, so they never trigger a query. `all` runs every dataset, not only those the pages use.
 */
export function useDatasetData(dashboardId: string, def: Definition, mode: "edit" | "view", pageIds: string[], values: FilterValues, refreshKey: number, all = false): DataStates {
  const [states, setStates] = useState<DataStates>({});
  const pageKey = pageIds.join(",");
  const sig = useMemo(() => {
    const need = neededDatasets(def, pageKey ? pageKey.split(",") : [], all);
    const filters = allFilters(def);
    const jobs: Job[] = def.datasets.filter((d) => need.has(d.id)).map((d) => ({ id: d.id, sql: d.sql, catalog: d.catalog, schema: d.schema, params: datasetParams(d, filters, values) }));
    return JSON.stringify({ jobs, mode, refreshKey });
  }, [def, pageKey, values, mode, refreshKey, all]);

  useEffect(() => {
    const { jobs, mode: m } = JSON.parse(sig) as { jobs: Job[]; mode: string };
    let live = true;
    const timer = window.setTimeout(() => {
      setStates((prev) => Object.fromEntries(jobs.map((j) => [j.id, prev[j.id]?.status === "ok" ? prev[j.id] : { status: "loading" as const }])));
      jobs.forEach(async (j) => {
        let next: DataStates[string];
        try {
          const data = m === "edit"
            ? await api<DataResult>("/api/dashboards/query", { method: "POST", body: JSON.stringify({ sql: j.sql, params: j.params, catalog: j.catalog, schema: j.schema }), quiet: true })
            : await api<DataResult>(`/api/dashboards/${dashboardId}/datasets/${j.id}/run`, { method: "POST", body: JSON.stringify({ version: "published", params: j.params }), quiet: true });
          next = { status: "ok", data };
        } catch (e) {
          next = { status: "error", message: errorMessage(e) };
        }
        if (live) setStates((prev) => ({ ...prev, [j.id]: next }));
      });
    }, 300);
    return () => { live = false; window.clearTimeout(timer); };
  }, [sig, dashboardId]);

  return states;
}
