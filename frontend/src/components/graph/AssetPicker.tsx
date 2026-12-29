// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import { SearchInput, cx, hueColor } from "@/components/shell";
import { styleOf } from "./kinds";
import type { GraphNode, SearchResult } from "./types";

/** Search box that finds assets in the graph (name, table name or description) and reports the one picked. */
export default function AssetPicker({ label, placeholder, valueName, kinds, onPick, className }: {
  label: string; placeholder: string; valueName?: string | null; kinds?: string[]; onPick: (n: GraphNode) => void; className?: string;
}) {
  const [text, setText] = useState("");
  const [items, setItems] = useState<GraphNode[]>([]);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const kindsKey = kinds?.join(",") ?? "";

  useEffect(() => {
    if (text.trim().length < 1) return;
    let live = true;
    const t = setTimeout(() => {
      const q = new URLSearchParams({ q: text.trim(), limit: "12" });
      if (kindsKey) q.set("kinds", kindsKey);
      api<SearchResult>(`/api/graph/search?${q}`, { quiet: true }).then((r) => { if (live) { setItems(r.items); setOpen(true); } }).catch(() => undefined);
    }, 220);
    return () => { live = false; clearTimeout(t); };
  }, [text, kindsKey]);

  useEffect(() => {
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, []);

  return (
    <div ref={box} className={cx("relative", className)}>
      <SearchInput aria-label={label} value={text} onValueChange={(v) => { setText(v); if (!v.trim()) { setItems([]); setOpen(false); } }} placeholder={valueName ? `${placeholder} (${valueName})` : placeholder}
        wrapperClassName="!w-[260px]" onFocus={() => { if (items.length) setOpen(true); }} onKeyDown={(e) => { if (e.key === "Escape") setOpen(false); }} />
      {open && text.trim() && (
        <ul role="listbox" aria-label={`${label} results`} className="absolute left-0 top-9 z-30 max-h-[340px] w-[340px] overflow-auto rounded-lg border border-[var(--border)] bg-[var(--pop)] p-1 shadow-[var(--shadow-menu)] backdrop-blur">
          {items.length === 0 && <li className="px-2 py-2 text-[13px] text-[var(--muted)]">No matching assets</li>}
          {items.map((n) => {
            const { icon: Icon, hue } = styleOf(n.kind);
            return (
              <li key={n.id} role="option" aria-selected="false">
                <button type="button" onClick={() => { onPick(n); setOpen(false); setText(""); setItems([]); }} className="flex w-full cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-[var(--hover)]">
                  <Icon size={15} className="shrink-0" style={{ color: hueColor(hue) }} />
                  <span className="min-w-0 flex-1"><span className="block truncate text-[13px]">{n.name}</span><span className="block truncate text-[11px] text-[var(--muted)]">{n.kind_label}{n.fqn ? ` · ${n.fqn}` : ""}</span></span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
