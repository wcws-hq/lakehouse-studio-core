// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useState } from "react";
import { useStored } from "./storage";

/** Column widths that the user can drag, persisted in localStorage under `storageKey`. */
export function useColumnWidths(storageKey: string, fallback: (id: string) => number) {
  const [stored, save] = useStored<Record<string, number>>(storageKey);
  const [live, setLive] = useState<Record<string, number>>({});
  const width = useCallback((id: string) => live[id] ?? stored?.[id] ?? fallback(id), [live, stored, fallback]);
  const startDrag = useCallback((id: string, start: number, e: React.PointerEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const x0 = e.clientX;
    let latest = start;
    const move = (ev: PointerEvent) => { latest = Math.max(60, Math.round(start + ev.clientX - x0)); setLive((l) => ({ ...l, [id]: latest })); };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      save({ ...(stored ?? {}), [id]: latest });
      setLive((l) => { const next = { ...l }; delete next[id]; return next; });
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  }, [save, stored]);
  return { width, startDrag };
}

/** Thin vertical divider at the right edge of a header cell; drag to resize. */
export function ResizeHandle({ onStart, label }: { onStart: (e: React.PointerEvent) => void; label: string }) {
  return (
    <span role="separator" aria-orientation="vertical" aria-label={`Resize ${label}`} onPointerDown={onStart} onClick={(e) => e.stopPropagation()}
      className="absolute right-0 top-0 flex h-full w-2 cursor-col-resize items-center justify-center">
      <span className="h-5 w-px bg-[var(--divider)] hover:bg-[var(--accent)]" />
    </span>
  );
}
