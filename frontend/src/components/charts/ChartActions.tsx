// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { RefObject } from "react";
import { Download, FileDown, Maximize2, MoreVertical, ZoomOut } from "lucide-react";
import { IconButton, Menu, type MenuEntry } from "@/components/shell";
import { useCapabilities } from "@/components/shell/useCapabilities";
import type { ChartHandle } from "./Chart";
import { downloadCsv, specToTable } from "./build";
import type { VizSpec } from "./spec";

/** Overflow menu shared by every chart: PNG and CSV export, zoom reset, full screen. */
export function ChartActions({ handle, spec, name, onFullscreen, extra }: {
  handle: RefObject<ChartHandle | null>;
  spec: VizSpec | null;
  name: string;
  onFullscreen?: () => void;
  extra?: MenuEntry[];
}) {
  const { resultsDownload } = useCapabilities();
  const items: MenuEntry[] = [];
  if (onFullscreen) items.push({ label: "Full screen", icon: <Maximize2 />, onSelect: onFullscreen });
  items.push({ label: "Download PNG", icon: <Download />, onSelect: () => handle.current?.png(name), disabled: !spec });
  if (resultsDownload) items.push({ label: "Download CSV", icon: <FileDown />, onSelect: () => spec && downloadCsv(specToTable(spec), name), disabled: !spec });
  if (spec?.type === "cartesian" && spec.zoom) items.push({ label: "Reset zoom", icon: <ZoomOut />, onSelect: () => handle.current?.resetZoom() });
  if (extra && extra.length > 0) items.push({ type: "separator" }, ...extra);
  return <Menu align="end" trigger={<IconButton size="sm" label="Chart actions" icon={<MoreVertical />} />} items={items} />;
}
