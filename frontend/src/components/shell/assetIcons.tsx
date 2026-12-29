// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Database, FolderOpen, FileCode, Shapes, Hammer, LayoutDashboard, NotebookText, ScanText, Table2, Columns3, Workflow, Folder, type LucideIcon } from "lucide-react";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";

/** Icon per asset type as returned by /api/discover/search and /api/home. */
export const ASSET_ICON: Record<string, LucideIcon> = {
  notebook: NotebookText,
  query: FileCode,
  dashboard: LayoutDashboard,
  table: Table2,
  view: Table2,
  column: Columns3,
  dbt_model: Hammer,
  vyx: VyxIcon,
  job: Workflow,
  docintel_project: ScanText,
  docintel_schema: ScanText,
  docintel_taxonomy: ScanText,
  docintel_policy: ScanText,
  folder: Folder,
  catalog: Shapes,
  schema: Database,
  volume: FolderOpen,
};
