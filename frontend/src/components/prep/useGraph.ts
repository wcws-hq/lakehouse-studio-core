// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useRef, useState } from "react";
import type { Graph } from "./types";

type Change = { history?: boolean; key?: string };
const COALESCE_MS = 900;

/** Graph state with undo and redo. Edits with the same `key` inside a short window share one undo step, so typing is not one step per letter. */
export function useGraph(initial: Graph) {
  const [graph, setState] = useState<Graph>(initial);
  const current = useRef(graph);
  const undoStack = useRef<Graph[]>([]);
  const redoStack = useRef<Graph[]>([]);
  const last = useRef<{ key: string; at: number } | null>(null);
  const [counts, setCounts] = useState({ undo: 0, redo: 0 });
  const sync = useCallback(() => setCounts({ undo: undoStack.current.length, redo: redoStack.current.length }), []);

  const apply = useCallback((next: Graph) => {
    current.current = next;
    setState(next);
  }, []);

  const set = useCallback((update: Graph | ((g: Graph) => Graph), opts: Change = {}) => {
    const next = typeof update === "function" ? update(current.current) : update;
    if (next === current.current) return;
    if (opts.history !== false) {
      const now = Date.now();
      const merge = opts.key !== undefined && last.current?.key === opts.key && now - last.current.at < COALESCE_MS;
      if (!merge) {
        undoStack.current.push(current.current);
        if (undoStack.current.length > 100) undoStack.current.shift();
        redoStack.current = [];
        sync();
      }
      last.current = opts.key !== undefined ? { key: opts.key, at: now } : null;
    }
    apply(next);
  }, [apply, sync]);

  /** Record the current graph as an undo step without changing it. Used when a drag starts. */
  const checkpoint = useCallback(() => {
    undoStack.current.push(current.current);
    redoStack.current = [];
    last.current = null;
    sync();
  }, [sync]);

  const undo = useCallback(() => {
    const prev = undoStack.current.pop();
    if (!prev) return;
    redoStack.current.push(current.current);
    last.current = null;
    apply(prev);
    sync();
  }, [apply, sync]);

  const redo = useCallback(() => {
    const next = redoStack.current.pop();
    if (!next) return;
    undoStack.current.push(current.current);
    last.current = null;
    apply(next);
    sync();
  }, [apply, sync]);

  return { graph, set, checkpoint, undo, redo, canUndo: counts.undo > 0, canRedo: counts.redo > 0 };
}
