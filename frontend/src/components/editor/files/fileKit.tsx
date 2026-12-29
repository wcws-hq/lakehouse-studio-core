// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { Bell, Blocks, File as FileIcon, FileTerminal, Folder, LayoutDashboard, NotebookText, type LucideIcon } from "lucide-react";
import { hueColor, type Hue } from "@/components/shell";
import type { FileKind, FileRef } from "../types";

/** Where each kind of workspace item opens. */
export function fileUrl(x: FileRef): string {
  switch (x.kind) {
    case "query": return `/sql?saved=${encodeURIComponent(x.id)}`;
    case "alert": return `/sql?alert=${encodeURIComponent(x.id)}`;
    case "notebook": return `/workspace/notebook/${encodeURIComponent(x.id)}`;
    case "file": return `/workspace/file/${encodeURIComponent(x.id)}`;
    case "dashboard": return `/dashboards/${encodeURIComponent(x.id)}`;
    case "prep": return `/prep/${encodeURIComponent(x.id)}`;
    case "folder": return `/workspace?f=${encodeURIComponent(x.id)}`;
  }
}

const FILE_ICON: Record<FileKind, LucideIcon> = {
  folder: Folder,
  query: FileTerminal,
  alert: Bell,
  notebook: NotebookText,
  file: FileIcon,
  dashboard: LayoutDashboard,
  prep: Blocks,
};

/** One hue per kind, the same everywhere a workspace item is listed. */
const FILE_HUE: Record<FileKind, Hue> = { folder: "blue", query: "cyan", alert: "amber", notebook: "violet", file: "cyan", dashboard: "emerald", prep: "rose" };

export const FILE_KIND_LABEL: Record<FileKind, string> = {
  folder: "Folder",
  query: "Query",
  alert: "Alert",
  notebook: "Notebook",
  file: "File",
  dashboard: "Dashboard",
  prep: "Visual data prep",
};

/** The icon element for a kind: folders are filled, everything else is line art, each in the hue of its kind. */
export function fileIcon(kind: FileKind, size = 16, className = ""): ReactNode {
  const Cmp = FILE_ICON[kind];
  const style = { color: hueColor(FILE_HUE[kind]) };
  if (kind === "folder") return <Cmp size={size} fill="currentColor" fillOpacity={0.35} strokeWidth={1.5} className={className} style={style} aria-hidden />;
  return <Cmp size={size} strokeWidth={1.6} className={className} style={style} aria-hidden />;
}
