// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useRef, useState } from "react";
import { postFiles } from "@/components/ingestion/upload";
import { errorMessage, formatBytes } from "../ui";
import type { WsNode } from "../types";
import type { FileLimits } from "./api";

export type UploadState = "waiting" | "sending" | "created" | "unchanged" | "updated" | "error";
export type UploadRow = {
  key: number;
  name: string;
  size: number;
  state: UploadState;
  message?: string;
  /** Kept for a name that is taken by a file with other content, so Replace can send it again. */
  retry?: File;
};

type Answer = { results: { name: string; status: "created" | "unchanged" | "updated" | "error"; node?: WsNode; error?: string; code?: number }[] };

const MIB = 1024 * 1024;
const limitMessage = (size: number, l: FileLimits) => `${formatBytes(size)} is over the ${l.max_file_bytes / MIB} MB limit for one file`;

/** Everything about a person's upload into one folder: per-file results, overall progress, and a Replace retry for names that are taken. */
export function useUploads(limits: FileLimits, onChanged: () => void) {
  const [rows, setRows] = useState<UploadRow[]>([]);
  const [sent, setSent] = useState({ done: 0, total: 0 });
  const [busy, setBusy] = useState(false);
  const key = useRef(0);
  const running = useRef(false); // state is stale within one event tick, so a second drop needs its own guard
  const target = useRef(""); // the folder of the current upload, kept for Replace

  const patch = useCallback((keys: number[], change: Partial<UploadRow> | ((r: UploadRow) => Partial<UploadRow>)) => {
    setRows((all) => all.map((r) => (keys.includes(r.key) ? { ...r, ...(typeof change === "function" ? change(r) : change) } : r)));
  }, []);

  const send = useCallback(async (queued: { key: number; file: File }[], overwrite: boolean) => {
    const total = queued.reduce((n, q) => n + q.file.size, 0);
    setSent({ done: 0, total });
    let done = 0;
    for (let i = 0; i < queued.length;) {
      const batch: typeof queued = [];
      let bytes = 0;
      while (i < queued.length && batch.length < limits.upload_max_files && (batch.length === 0 || bytes + queued[i].file.size <= limits.upload_max_bytes)) {
        bytes += queued[i].file.size;
        batch.push(queued[i++]);
      }
      const keys = batch.map((b) => b.key);
      patch(keys, { state: "sending", message: undefined });
      try {
        const answer = await postFiles<Answer>("/api/workspace/files/upload", batch.map((b) => b.file), (p) => setSent({ done: done + p.sent, total }),
          { parent_id: target.current, overwrite: overwrite ? "true" : "false" });
        batch.forEach((b, n) => {
          const r = answer.results[n];
          const taken = r?.status === "error" && r.code === 409 && /different content/.test(r.error ?? "");
          patch([b.key], r ? { state: r.status, message: r.status === "error" ? r.error : undefined, retry: taken ? b.file : undefined } : { state: "error", message: "The server sent no answer for this file" });
        });
      } catch (e) {
        patch(keys, { state: "error", message: errorMessage(e) });
      }
      done += bytes;
      setSent({ done, total });
    }
  }, [limits, patch]);

  const start = useCallback(async (parentId: string, files: File[], refused: { name: string; message: string }[] = []) => {
    if (running.current) return;
    running.current = true;
    target.current = parentId;
    setBusy(true);
    const made: UploadRow[] = [
      ...files.map((f) => ({ key: ++key.current, name: f.name, size: f.size, state: "waiting" as UploadState })),
      ...refused.map((r) => ({ key: ++key.current, name: r.name, size: 0, state: "error" as UploadState, message: r.message })),
    ];
    const queued: { key: number; file: File }[] = [];
    files.forEach((file, n) => {
      if (file.size > limits.max_file_bytes) made[n] = { ...made[n], state: "error", message: limitMessage(file.size, limits) };
      else queued.push({ key: made[n].key, file });
    });
    setRows(made);
    try {
      await send(queued, false);
    } finally {
      running.current = false;
      setBusy(false);
      onChanged();
    }
  }, [limits, onChanged, send]);

  const replace = useCallback(async () => {
    if (running.current) return;
    const again = rows.filter((r) => r.retry).map((r) => ({ key: r.key, file: r.retry as File }));
    if (again.length === 0) return;
    running.current = true;
    setBusy(true);
    try {
      await send(again, true);
    } finally {
      running.current = false;
      setBusy(false);
      onChanged();
    }
  }, [onChanged, rows, send]);

  const dismiss = useCallback(() => { if (!running.current) setRows([]); }, []);
  return { rows, busy, progress: sent.total > 0 ? Math.min(1, sent.done / sent.total) : 0, start, replace, dismiss };
}
