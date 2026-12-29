// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { errorMessage } from "./ui";

type SaveStatus = "saved" | "dirty" | "saving" | "error";

export interface AutosaveState {
  status: SaveStatus;
  error: string | null;
  touch: () => void;
  flush: () => Promise<void>;
  /** Drops pending changes: the caller replaced the content with what is saved. */
  discard: () => void;
}

/**
 * Debounced autosave. Call `touch()` from change handlers after updating the source of truth;
 * `save` must read the latest value itself (usually from a ref). Pending changes flush on unmount.
 */
export function useAutosave(save: () => Promise<void>, delay = 900): AutosaveState {
  const [status, setStatus] = useState<SaveStatus>("saved");
  const [error, setError] = useState<string | null>(null);
  const saveRef = useRef(save);
  const timer = useRef<number | undefined>(undefined);
  const dirty = useRef(false);
  const chain = useRef<Promise<void>>(Promise.resolve());

  useEffect(() => { saveRef.current = save; });

  const flush = useCallback(() => {
    clearTimeout(timer.current);
    if (!dirty.current) return chain.current;
    dirty.current = false;
    setStatus("saving");
    chain.current = chain.current
      .then(() => saveRef.current())
      .then(() => {
        setError(null);
        setStatus(dirty.current ? "dirty" : "saved");
      }, (e) => {
        dirty.current = true;
        setError(errorMessage(e));
        setStatus("error");
      });
    return chain.current;
  }, []);

  const touch = useCallback(() => {
    dirty.current = true;
    setStatus("dirty");
    clearTimeout(timer.current);
    timer.current = window.setTimeout(flush, delay);
  }, [delay, flush]);

  const discard = useCallback(() => {
    clearTimeout(timer.current);
    dirty.current = false;
    setError(null);
    setStatus("saved");
  }, []);

  useEffect(() => () => { flush(); }, [flush]);

  return { status, error, touch, flush, discard };
}
