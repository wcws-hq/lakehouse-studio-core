// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/app/lib";
import { toast } from "@/components/shell/toast";
import { newJobIn } from "./draft";
import type { Job, Kind } from "./types";

/**
 * Creates a job or ETL pipeline right away (named by time, empty except for a pipeline's dbt task) and opens it on its Tasks tab.
 * It runs from a click and never from a page's mount: Next keeps pages the person has left alive in a hidden state and shows them again on the next visit,
 * so a page that created something in a mount effect would not create anything the second time it was opened (its spinner would never end).
 */
export function useCreateJob(): (kind: Kind) => Promise<void> {
  const router = useRouter();
  const busy = useRef(false);
  return async (kind) => {
    if (busy.current) return;
    busy.current = true;
    try {
      const job = await api<Job>("/api/jobs", { method: "POST", body: JSON.stringify(newJobIn(kind)) });
      toast.success(`${kind === "pipeline" ? "Pipeline" : "Job"} created`);
      router.push(`/jobs/${job.id}?tab=tasks`);
    } catch (e) { toast.error(e); } finally { busy.current = false; }
  };
}
