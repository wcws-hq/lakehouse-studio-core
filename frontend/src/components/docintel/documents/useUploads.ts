// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/app/lib";
import { toast } from "@/components/shell";
import { getEngine } from "@/components/catalog/api";
import { api, uploadDocument, useLatest } from "../api";
import { fmtBytes, parseTime } from "../ui";
import type { DocMeta, DocumentRecord, RunRecord } from "../types";

/** Files sent at the same time. */
const UPLOAD_CONCURRENCY = 3;
const MB = 1048576;
/** A document older than the request by more than this existed before it: the server answered with the stored copy of identical content. */
const EXISTING_AFTER_MS = 2000;

type UploadTask =
  | { kind: "file"; file: File }
  | { kind: "volume"; path: string }
  | { kind: "url"; url: string };

export type UploadState = "queued" | "uploading" | "uploaded" | "failed" | "canceled";

export type UploadItem = {
  id: string;
  name: string;
  size: number | null;
  task: UploadTask;
  state: UploadState;
  error: string | null;
  /** False for a file the pre-check refused: sending it again would fail the same way. */
  retryable: boolean;
  document: DocumentRecord | null;
  /** The project already held identical content; nothing new was stored. */
  duplicate: boolean;
  /** `started`: a process run was queued for the document. `failed`: it could not be queued (`processError`). */
  process: "off" | "started" | "failed";
  processError: string | null;
  runId: string | null;
};

export type UploadRules = {
  formats: DocMeta["formats"];
  /** Lower case extensions without the dot; empty while the meta is not loaded (the server then decides). */
  extensions: Set<string>;
  /** Value for `<input accept>`. */
  accept: string | undefined;
  /** Effective per-file limit: the workspace limit, lowered by the project's own. Null while unknown. */
  maxBytes: number | null;
};

/** Supported types and the size limit from `GET /api/docintel/meta`, refined by the project's `max_file_mb`. */
export function useUploadRules(meta: DocMeta | null, projectMaxMb: number | null | undefined): UploadRules {
  return useMemo(() => {
    const formats = meta?.formats ?? [];
    const extensions = new Set(formats.flatMap((f) => f.extensions.map((e) => e.toLowerCase())));
    const limits = [meta?.limits.max_file_bytes, projectMaxMb ? projectMaxMb * MB : undefined].filter((n): n is number => typeof n === "number" && n > 0);
    return {
      formats,
      extensions,
      accept: extensions.size ? [...extensions].map((e) => `.${e}`).join(",") : undefined,
      maxBytes: limits.length ? Math.min(...limits) : null,
    };
  }, [meta, projectMaxMb]);
}

function extensionOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot + 1).toLowerCase();
}

/** The reason a file cannot be added, in a sentence for the person, or null when it may be sent. */
export function precheck(name: string, size: number | null, rules: UploadRules): string | null {
  if (rules.extensions.size > 0 && !rules.extensions.has(extensionOf(name))) {
    return `${name} is not a supported type. Supported formats: ${rules.formats.map((f) => f.label).join(", ")}.`;
  }
  if (size === 0) return `${name} is empty.`;
  if (size !== null && rules.maxBytes !== null && size > rules.maxBytes) return `${name} is ${fmtBytes(size)}; the limit is ${fmtBytes(rules.maxBytes)} per file.`;
  return null;
}

export function nameOfPath(path: string): string {
  return path.split("/").filter(Boolean).pop() ?? path;
}

function nameOfUrl(raw: string): string {
  try {
    const url = new URL(raw);
    return decodeURIComponent(url.pathname.split("/").filter(Boolean).pop() ?? url.hostname);
  } catch {
    return raw;
  }
}

/** What the queue shows for a task before the server has named the document. */
function describe(task: UploadTask): { name: string; size: number | null } {
  if (task.kind === "file") return { name: task.file.name, size: task.file.size };
  return { name: task.kind === "volume" ? nameOfPath(task.path) : nameOfUrl(task.url), size: null };
}

type Context = { projectId: string; rules: UploadRules; processAfter: boolean; knownIds: ReadonlySet<string> };

/**
 * The upload queue of the Documents tab. Files, volume paths and URLs wait in one list and are stored three at a time
 * (`POST /documents` or `POST /documents/register`); each item can be canceled while it sends and retried when it failed. With `processAfter`, a new
 * document is handed to `POST /process` (not waiting) as soon as it is stored. `onSettled` runs after items finish (debounced) so the list reloads.
 */
export function useUploads(ctx: Context & { onSettled: () => void }) {
  const [items, setItems] = useState<UploadItem[]>([]);
  const itemsRef = useRef<UploadItem[]>([]);
  const controllers = useRef(new Map<string, AbortController>());
  const waiters = useRef(new Map<string, (item: UploadItem) => void>());
  const stored = useRef(new Set<string>());
  const tally = useRef({ added: 0, existing: 0, failed: 0, started: 0, processFailed: 0 });
  const settleTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const sequence = useRef(0);
  const pumpRef = useRef<() => void>(() => {});
  const live = useRef<Context>(ctx);
  useEffect(() => { live.current = { projectId: ctx.projectId, rules: ctx.rules, processAfter: ctx.processAfter, knownIds: ctx.knownIds }; });
  const onSettled = useLatest(ctx.onSettled);

  const commit = useCallback((change: (cur: UploadItem[]) => UploadItem[]) => {
    itemsRef.current = change(itemsRef.current);
    setItems(itemsRef.current);
  }, []);
  const patch = useCallback((id: string, part: Partial<UploadItem>) => commit((cur) => cur.map((i) => (i.id === id ? { ...i, ...part } : i))), [commit]);

  const drained = useCallback(() => {
    const t = tally.current;
    tally.current = { added: 0, existing: 0, failed: 0, started: 0, processFailed: 0 };
    const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
    const done = [t.added && `${plural(t.added, "document")} added`, t.existing && `${plural(t.existing, "file")} already in the project`, t.started && `processing started for ${t.started}`]
      .filter(Boolean).join(", ");
    const problems = [t.failed && `${plural(t.failed, "file")} failed`, t.processFailed && `processing could not start for ${t.processFailed}`].filter(Boolean).join(", ");
    if (!done && !problems) return;
    const text = [done, problems].filter(Boolean).join("; ");
    const sentence = text.charAt(0).toUpperCase() + text.slice(1);
    if (!problems) toast.success(sentence);
    else if (done) toast.warning(sentence);
    else toast.error(sentence);
  }, []);

  const execute = useCallback(async (item: UploadItem) => {
    const controller = new AbortController();
    controllers.current.set(item.id, controller);
    const { signal } = controller;
    const { projectId, processAfter, knownIds } = live.current;
    const startedAt = Date.now();
    patch(item.id, { state: "uploading", error: null, processError: null, process: "off", runId: null });

    let final: UploadItem;
    try {
      const task = item.task;
      let document: DocumentRecord;
      if (task.kind === "file") {
        document = await uploadDocument(projectId, task.file, { signal });
      } else {
        const engine = getEngine();
        const source = task.kind === "volume"
          ? { kind: "volume", path: task.path, ...(engine ? { catalog_engine: engine } : {}) }
          : { kind: "url", url: task.url };
        document = await api<DocumentRecord>("/api/docintel/documents/register", { method: "POST", body: JSON.stringify({ project_id: projectId, source }), quiet: true, signal });
      }
      const createdAt = parseTime(document.created_at)?.getTime();
      const duplicate = knownIds.has(document.id) || stored.current.has(document.id) || (createdAt !== undefined && createdAt < startedAt - EXISTING_AFTER_MS);
      stored.current.add(document.id);

      let process: UploadItem["process"] = "off";
      let runId: string | null = null;
      let processError: string | null = null;
      if (processAfter && !duplicate) {
        try {
          const run = await api<RunRecord>("/api/docintel/process", { method: "POST", body: JSON.stringify({ document_id: document.id, project_id: projectId, options: { wait: false } }), quiet: true, signal });
          process = "started";
          runId = run.id;
        } catch (e) {
          process = "failed";
          processError = e instanceof DOMException && e.name === "AbortError" ? "Processing was canceled." : e instanceof Error ? e.message : String(e);
        }
      }
      tally.current[duplicate ? "existing" : "added"] += 1;
      if (process === "started") tally.current.started += 1;
      if (process === "failed") tally.current.processFailed += 1;
      final = { ...item, state: "uploaded", error: null, document, duplicate, process, processError, runId };
    } catch (e) {
      const aborted = e instanceof DOMException && e.name === "AbortError";
      if (!aborted) tally.current.failed += 1;
      // a 4xx answer other than "try later" (408, 429) says this file is refused for good (empty, unsupported, damaged, too large, an expanding archive): sending it again fails the same way
      const refusedForGood = e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 408 && e.status !== 429;
      final = { ...item, state: aborted ? "canceled" : "failed", error: aborted ? null : e instanceof Error ? e.message : String(e), retryable: !refusedForGood };
    }
    controllers.current.delete(item.id);
    patch(item.id, final);
    waiters.current.get(item.id)?.(final);
    waiters.current.delete(item.id);

    pumpRef.current();
    const open = itemsRef.current.some((i) => i.state === "queued" || i.state === "uploading");
    clearTimeout(settleTimer.current);
    if (open) {
      settleTimer.current = setTimeout(() => onSettled(), 800);
    } else {
      onSettled();
      drained();
    }
  }, [patch, drained, onSettled]);

  const pump = useCallback(() => {
    const cur = itemsRef.current;
    const free = UPLOAD_CONCURRENCY - cur.filter((i) => i.state === "uploading").length;
    if (free <= 0) return;
    for (const next of cur.filter((i) => i.state === "queued").slice(0, free)) void execute(next);
  }, [execute]);
  useEffect(() => { pumpRef.current = pump; }, [pump]);

  /** Adds tasks to the queue. A file the pre-check refuses is listed as failed with the reason. Returns the new item ids. */
  const enqueue = useCallback((tasks: UploadTask[]): string[] => {
    const { rules } = live.current;
    const created: UploadItem[] = tasks.map((task) => {
      const { name, size } = describe(task);
      const refusal = task.kind === "url" ? null : precheck(name, size, rules);
      return {
        id: `up-${++sequence.current}`, name, size, task, state: refusal ? "failed" : "queued", error: refusal, retryable: !refusal,
        document: null, duplicate: false, process: "off", processError: null, runId: null,
      };
    });
    if (created.length === 0) return [];
    const refused = created.filter((i) => i.state === "failed");
    commit((cur) => [...cur, ...created]);
    if (refused.length === created.length) { // nothing will run, so nothing would report the outcome later
      toast.error(refused.length === 1 ? refused[0].error : `${refused.length} files cannot be added. The upload queue lists the reasons.`);
    } else {
      tally.current.failed += refused.length;
      pumpRef.current();
    }
    return created.map((i) => i.id);
  }, [commit]);

  /** Adds one task and resolves with its final state (a dialog that shows the server's answer in place). The task must pass the pre-check, as a URL does. */
  const enqueueAndWait = useCallback((task: UploadTask): Promise<UploadItem> => {
    const { promise, resolve } = Promise.withResolvers<UploadItem>();
    const [id] = enqueue([task]);
    waiters.current.set(id, resolve);
    return promise;
  }, [enqueue]);

  const cancel = useCallback((id: string) => {
    const controller = controllers.current.get(id);
    if (controller) { controller.abort(); return; }
    patch(id, { state: "canceled" });
  }, [patch]);

  const cancelAll = useCallback(() => {
    for (const i of itemsRef.current) if (i.state === "queued") patch(i.id, { state: "canceled" });
    controllers.current.forEach((c) => c.abort());
  }, [patch]);

  const retry = useCallback((id: string) => {
    patch(id, { state: "queued", error: null });
    pumpRef.current();
  }, [patch]);

  const retryFailed = useCallback(() => {
    for (const i of itemsRef.current) if ((i.state === "failed" && i.retryable) || i.state === "canceled") patch(i.id, { state: "queued", error: null });
    pumpRef.current();
  }, [patch]);

  const remove = useCallback((id: string) => commit((cur) => cur.filter((i) => i.id !== id || i.state === "uploading")), [commit]);
  const clearFinished = useCallback(() => commit((cur) => cur.filter((i) => i.state === "queued" || i.state === "uploading")), [commit]);

  const busy = items.some((i) => i.state === "queued" || i.state === "uploading");
  useEffect(() => {
    if (!busy) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);
  useEffect(() => {
    const running = controllers.current;
    const timer = settleTimer;
    return () => { running.forEach((c) => c.abort()); clearTimeout(timer.current); };
  }, []);

  return { items, busy, enqueue, enqueueAndWait, cancel, cancelAll, retry, retryFailed, remove, clearFinished };
}
