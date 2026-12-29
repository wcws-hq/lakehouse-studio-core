// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Calendar, Clock, Braces, SquareCheck, Table2, NotebookText, FileCode, LayoutDashboard, type LucideIcon } from "lucide-react";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import type { LineageKind } from "./types";

const glyph = (t: string) => <span aria-hidden className="inline-flex h-4 min-w-4 items-center justify-center font-mono text-[9px] font-semibold leading-none tracking-tighter">{t}</span>;

/** Column type glyph in a family color: numbers blue, text violet, dates amber, booleans emerald, nested types cyan. */
export function ColumnTypeIcon({ type }: { type: string }) {
  const t = type.toLowerCase();
  const tag = (color: string, node: React.ReactNode) => <span title={type} className="inline-flex" style={{ color: `var(--${color})` }}>{node}</span>;
  if (/decimal|numeric|double|float|real/.test(t)) return tag("accent", glyph(".00"));
  if (/int|serial|long/.test(t)) return tag("accent", glyph("123"));
  if (/timestamp|datetime|time/.test(t)) return tag("accent-5", <Clock size={14} />);
  if (/date/.test(t)) return tag("accent-5", <Calendar size={14} />);
  if (/bool/.test(t)) return tag("accent-4", <SquareCheck size={14} />);
  if (/struct|map|list|array|\[\]|json/.test(t)) return tag("accent-3", <Braces size={14} />);
  return tag("accent-2", glyph("ABC"));
}

export const KIND_ICON: Record<LineageKind, LucideIcon> = {
  table: Table2, view: Table2, notebook: NotebookText, query: FileCode, dashboard: LayoutDashboard, vyx: VyxIcon,
};
