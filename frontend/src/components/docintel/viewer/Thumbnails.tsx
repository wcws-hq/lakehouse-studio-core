// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { ImageOff } from "lucide-react";
import { pageImageUrl } from "../api";
import { cx } from "../ui";
import type { DocPage } from "../types";

const ITEM_H = 132;

function Thumb({ documentId, number }: { documentId: string; number: number }) {
  const [failed, setFailed] = useState(false);
  if (failed) return <ImageOff size={16} className="text-[var(--faint)]" aria-hidden />;
  return (
    // eslint-disable-next-line @next/next/no-img-element -- a small JPEG served by the API with the user's session; next/image cannot proxy it
    <img src={pageImageUrl(documentId, number, true)} alt="" loading="lazy" draggable={false} onError={() => setFailed(true)} className="max-h-full max-w-full rounded-[2px] object-contain" />
  );
}

/** The page strip: one small image per page, rendered only for the rows in view so a long document costs a handful of requests. */
export function Thumbnails({ documentId, pages, page, onPage }: { documentId: string; pages: DocPage[]; page: number; onPage: (n: number) => void }) {
  const scroller = useRef<HTMLDivElement>(null);
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual returns unmemoizable functions; React Compiler skipping this component is intended
  const rows = useVirtualizer({ count: pages.length, getScrollElement: () => scroller.current, estimateSize: () => ITEM_H, overscan: 3, initialRect: { width: 96, height: 600 } });
  const index = pages.findIndex((p) => p.number === page);
  useEffect(() => { if (index >= 0) rows.scrollToIndex(index, { align: "auto" }); }, [index]); // eslint-disable-line react-hooks/exhaustive-deps -- `rows` is a new object every render; the page index is the trigger
  return (
    <nav aria-label="Pages" ref={scroller} className="h-full w-[96px] shrink-0 overflow-y-auto border-r border-[var(--divider)] bg-[var(--surface-1)] [scrollbar-width:thin]">
      <ul className="relative m-0 list-none p-0" style={{ height: rows.getTotalSize() }}>
        {rows.getVirtualItems().map((v) => {
          const p = pages[v.index];
          const on = p.number === page;
          return (
            <li key={p.number} className="absolute inset-x-0 flex justify-center" style={{ top: v.start, height: v.size }}>
              <button type="button" aria-label={`Page ${p.number}`} aria-current={on ? "page" : undefined} onClick={() => onPage(p.number)}
                className={cx("my-1 flex w-[80px] cursor-pointer flex-col items-center gap-1 rounded-md border p-1 outline-offset-2 focus-visible:outline-2 focus-visible:outline-[var(--focus)]",
                  on ? "border-[var(--accent)] bg-[var(--selected)]" : "border-transparent hover:bg-[var(--hover)]")}>
                <span className="flex h-[96px] w-full items-center justify-center overflow-hidden rounded-[3px] border border-[var(--line)] bg-[var(--surface-3)]"><Thumb documentId={documentId} number={p.number} /></span>
                <span className={cx("text-[11px] tabular-nums", on ? "font-semibold text-[var(--accent-text)]" : "text-[var(--muted)]")}>{p.number}</span>
              </button>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
