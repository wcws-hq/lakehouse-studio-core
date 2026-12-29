// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Ellipsis } from "lucide-react";
import { IconButton, Menu, type MenuEntry } from "@/components/shell";

/** The "..." button of a table row and the menu it opens. Renders nothing when the row has no action. */
export default function RowActions({ label, items }: { label: string; items: MenuEntry[] }) {
  if (items.length === 0) return null;
  return <Menu align="end" trigger={<IconButton label={label} icon={<Ellipsis />} size="sm" />} items={items} />;
}
