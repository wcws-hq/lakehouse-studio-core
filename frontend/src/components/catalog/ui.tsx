// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { AlertCircle, X } from "lucide-react";
import { Button, EmptyState, Skeleton, toast } from "@/components/shell";

/**
 * Runs a dialog's action one at a time: a second click or Enter while it runs does nothing. A failure is shown as a toast and the dialog
 * stays usable; on success `busy` stays true because the caller closes or leaves the dialog.
 */
export function useSubmit(action: () => Promise<void>) {
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  async function submit() {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      await action();
    } catch (e) {
      toast.error(e);
      running.current = false;
      setBusy(false);
    }
  }
  return { busy, submit };
}

/** Fetch with a dependency key. `data` survives reloads of the same key so tables do not flash empty. */
export function useAsync<T>(fn: () => Promise<T>, key: string) {
  const [tick, setTick] = useState(0);
  const [res, setRes] = useState<{ base: string; tick: number; data?: T; error?: string } | null>(null);
  useEffect(() => {
    let live = true;
    fn().then(
      (data) => live && setRes({ base: key, tick, data }),
      (e: Error) => live && setRes({ base: key, tick, error: e.message }),
    );
    return () => { live = false; };
    // fn is recreated each render; the key is the contract for when to refetch
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, tick]);
  const current = res && res.base === key ? res : null;
  return {
    data: current?.data,
    error: current?.error,
    loading: !current || current.tick !== tick,
    reload: useCallback(() => setTick((t) => t + 1), []),
  };
}

/** Skeleton of a page that is still loading. `label` adds a line of text under the placeholder bars. */
export function Loading({ label }: { label?: string }) {
  return (
    <div role="status" aria-label={label ?? "Loading"} className="flex flex-col gap-3 py-4">
      <Skeleton className="h-5 w-48" />
      {Array.from({ length: 5 }, (_, i) => <Skeleton key={i} className="h-9 w-full" style={{ opacity: 1 - i * 0.15 }} />)}
      {label && <span className="text-[var(--muted)]">{label}</span>}
    </div>
  );
}

/** Tinted error banner with a dismiss button. */
export function ErrorBox({ message }: { message: ReactNode }) {
  const [hidden, setHidden] = useState(false);
  if (hidden) return null;
  return (
    <div role="alert" className="flex items-center gap-3 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2.5 text-[var(--err)]">
      <AlertCircle size={16} className="shrink-0" />
      <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">{message}</span>
      <button type="button" aria-label="Dismiss" className="shrink-0 rounded hover:opacity-80" onClick={() => setHidden(true)}><X size={14} /></button>
    </div>
  );
}

/** A whole object page that could not load (it was deleted, renamed, or the engine refused): says why and leads back to the catalog. */
export function LoadFailed({ message }: { message: string }) {
  return <EmptyState art="search" className="pt-16" title="This object could not be opened" description={message} action={<Button href="/catalog">Back to the catalog</Button>} />;
}
