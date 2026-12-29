// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback } from "react";
import { toast } from "@/components/shell";
import { projectHref } from "../ProjectShell";
import { send } from "../api";
import type { BatchRecord, ConfigRef, DocumentRow, RunRecord } from "../types";

/** More documents than this are started as one batch (progress, retries, cancel); fewer are sent to `POST /process` one by one. */
export const BATCH_THRESHOLD = 5;
const DELETE_CHUNK = 4;

export type VersionChoice = { schema_ref?: ConfigRef | null; taxonomy_ref?: ConfigRef | null; policy_ref?: ConfigRef | null };

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Writes of the Documents tab: process, re-run with chosen versions and delete. Each reports its outcome with a toast and returns the ids that succeeded. */
export function useDocActions(projectId: string, onChanged: () => void) {
  /** Starts processing. `choice` re-runs with other versions and turns result reuse off. */
  const start = useCallback(async (docs: DocumentRow[], choice?: VersionChoice): Promise<boolean> => {
    const options: Record<string, unknown> = choice ? { reuse: false, ...choice } : {};
    if (docs.length > BATCH_THRESHOLD) {
      const stamp = new Date().toISOString().slice(0, 16).replace("T", " ");
      const name = `${choice ? "Re-run" : "Process"} ${plural(docs.length, "document")}, ${stamp}`;
      try {
        const batch = await send<BatchRecord>("POST", "/api/docintel/batches", { project_id: projectId, name, source: { kind: "documents", document_ids: docs.map((d) => d.id) }, options });
        toast.success(`Started a batch of ${plural(docs.length, "document")}`, { description: batch.name, action: { label: "Open batch", href: projectHref(projectId, "batches", batch.id) } });
        onChanged();
        return true;
      } catch {
        return false; // the api helper already showed the server's message
      }
    }
    const results = await Promise.allSettled(docs.map((d) => send<RunRecord>("POST", "/api/docintel/process", { document_id: d.id, project_id: projectId, options: { ...options, wait: false } }, true)));
    const failed = results.flatMap((r, i) => (r.status === "rejected" ? [{ doc: docs[i], message: r.reason instanceof Error ? r.reason.message : String(r.reason) }] : []));
    const ok = docs.length - failed.length;
    onChanged();
    if (failed.length === 0) {
      toast.success(`${choice ? "Re-run" : "Processing"} started for ${plural(ok, "document")}`);
      return true;
    }
    const reason = `${failed[0].doc.filename}: ${failed[0].message}`;
    if (ok > 0) toast.warning(`Started ${ok} of ${docs.length}; ${failed.length} could not start`, { description: reason });
    else toast.error(`Processing could not start for ${plural(failed.length, "document")}`, { description: reason });
    return ok > 0;
  }, [projectId, onChanged]);

  /** Deletes documents a few at a time. Returns the ids that were deleted. */
  const remove = useCallback(async (docs: DocumentRow[]): Promise<string[]> => {
    const deleted: string[] = [];
    const failed: { doc: DocumentRow; message: string }[] = [];
    for (let i = 0; i < docs.length; i += DELETE_CHUNK) {
      const chunk = docs.slice(i, i + DELETE_CHUNK);
      const results = await Promise.allSettled(chunk.map((d) => send<unknown>("DELETE", `/api/docintel/documents/${encodeURIComponent(d.id)}`, undefined, true)));
      results.forEach((r, k) => {
        if (r.status === "fulfilled") deleted.push(chunk[k].id);
        else failed.push({ doc: chunk[k], message: r.reason instanceof Error ? r.reason.message : String(r.reason) });
      });
    }
    onChanged();
    if (failed.length === 0) {
      toast.success(`Deleted ${plural(deleted.length, "document")}`);
    } else {
      const reason = `${failed[0].doc.filename}: ${failed[0].message}`;
      const text = deleted.length > 0 ? `Deleted ${deleted.length} of ${docs.length}; ${failed.length} could not be deleted` : `${plural(failed.length, "document")} could not be deleted`;
      if (deleted.length > 0) toast.warning(text, { description: reason }); else toast.error(text, { description: reason });
    }
    return deleted;
  }, [onChanged]);

  return { start, remove };
}
