// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, type ReactNode, type RefObject } from "react";
import { Copy } from "lucide-react";
import { Badge, IconButton, Popover } from "@/components/shell";
import { ColumnGlyph } from "./ColumnGlyph";

type Props = {
  anchorRef: RefObject<HTMLElement | null>;
  open: boolean;
  onClose: () => void;
  column: string;
  type?: string;
  /** Full value, already indented for nested data. */
  text: string;
  onCopy: () => void;
};

/** JSON text longer than this is shown plain: coloring hundreds of thousands of tokens would stall the popover. */
const MAX_COLORED = 150_000;
const TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[{}[\],:]/g;

/** JSON with keys, strings, numbers and literals in the accent hues. Returns null when the text is not JSON. */
function colorJson(text: string): ReactNode[] | null {
  if (text.length > MAX_COLORED || !/^\s*[[{]/.test(text)) return null;
  try {
    JSON.parse(text);
  } catch {
    return null;
  }
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(TOKEN)) {
    const at = m.index;
    if (at > last) out.push(text.slice(last, at));
    const color = m[1] !== undefined ? (m[2] !== undefined ? "var(--accent-3)" : "var(--accent-4)") : m[3] !== undefined ? "var(--accent-2)" : /^[{}[\],:]$/.test(m[0]) ? "var(--faint)" : "var(--accent-5)";
    out.push(<span key={at} style={{ color }}>{m[0]}</span>);
    last = at + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/** The whole value of one cell: nested data indented and colored, long text wrapped. */
export function CellViewer({ anchorRef, open, onClose, column, type, text, onCopy }: Props) {
  const colored = useMemo(() => colorJson(text), [text]);
  return (
    <Popover anchorRef={anchorRef} open={open} onClose={onClose} className="flex max-h-[440px] w-[560px] max-w-[calc(100vw-16px)] flex-col" role="dialog" label={`Value of ${column}`}>
      <div className="flex h-10 shrink-0 items-center gap-2 border-b border-[var(--divider)] pl-3 pr-1.5">
        <ColumnGlyph type={type ?? "STRING"} />
        <span className="min-w-0 flex-1 truncate font-semibold">{column}</span>
        <Badge>{text.length.toLocaleString()} characters</Badge>
        <IconButton label="Copy value" icon={<Copy />} size="sm" onClick={onCopy} />
      </div>
      <pre className="mono min-h-0 flex-1 overflow-auto whitespace-pre-wrap break-words bg-[var(--surface-1)] p-3 text-[12px] leading-[18px] rounded-b-lg">{colored ?? text}</pre>
    </Popover>
  );
}
