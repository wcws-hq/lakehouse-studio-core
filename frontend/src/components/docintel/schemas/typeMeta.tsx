// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { Binary, Braces, Brackets, CalendarDays, Coins, Hash, ListChecks, ToggleLeft, Type } from "lucide-react";
import type { FieldSpec, FieldType } from "../types";

/** Name, icon and one line of help for each field type. */
export const TYPE_META: Record<FieldType, { label: string; icon: ReactNode; hint: string }> = {
  string: { label: "Text", icon: <Type />, hint: "Any text" },
  number: { label: "Number", icon: <Hash />, hint: "A decimal number" },
  integer: { label: "Integer", icon: <Binary />, hint: "A whole number" },
  boolean: { label: "Yes or no", icon: <ToggleLeft />, hint: "True or false" },
  date: { label: "Date", icon: <CalendarDays />, hint: "Normalized to YYYY-MM-DD" },
  enum: { label: "Choice", icon: <ListChecks />, hint: "One of a fixed list of values" },
  currency: { label: "Currency", icon: <Coins />, hint: "An amount with its currency code" },
  array: { label: "List", icon: <Brackets />, hint: "Several values, or the rows of a table" },
  object: { label: "Group", icon: <Braces />, hint: "Named properties that belong together" },
};

/** "List of objects with 4 columns", "Choice of 3 values": the one line under a field's name. */
export function fieldSummary(f: FieldSpec): string {
  if (f.type === "array") return f.item_type === null ? `List of rows, ${f.fields.length} ${f.fields.length === 1 ? "column" : "columns"}` : `List of ${TYPE_META[f.item_type].label.toLowerCase()}`;
  if (f.type === "object") return `Group of ${f.fields.length} ${f.fields.length === 1 ? "property" : "properties"}`;
  if (f.type === "enum") return `Choice of ${(f.enum ?? []).length} values`;
  return TYPE_META[f.type].label;
}
