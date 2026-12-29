// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { fileUrl } from "@/components/editor/files/fileKit";

export type NodeKind = "folder" | "notebook" | "query" | "file";

export type WsNode = {
  id: string;
  parent_id: string | null;
  name: string;
  kind: NodeKind;
  language: string | null;
  owner: string;
  created_at: number;
  updated_at: number;
  opened_at: number | null;
  open_count: number;
  starred: boolean;
  trashed_at: number | null;
  path: string;
  is_root: boolean;
  origin_path?: string;
  /** True when private mode is on and only the creator, admins and people named in an access list can see the item. */
  private?: boolean;
  /** In the Trash listing only: whether the person may restore the item or delete it for good. */
  can_manage?: boolean;
  /** Files only: size in bytes, sha256 of the content, content type hint and whether the editor can open it as text. */
  size?: number | null;
  sha256?: string | null;
  mime?: string | null;
  text?: boolean;
};

export type Crumb = { id: string; name: string };
export type TreeFolder = { id: string; parent_id: string | null; name: string };

export type Table = { type: "table"; columns: string[]; types?: string[]; rows: unknown[][]; truncated: boolean };
type TextOut = { type: "text"; text: string };
type ImageOut = { type: "image"; mime: string; data: string };
type HtmlOut = { type: "html"; html: string };
type CellError = { ename: string; evalue: string; traceback: string };

export type CellOutput = {
  ran_at: number;
  duration_ms: number;
  stdout: string;
  stderr: string;
  items: (Table | TextOut | ImageOut | HtmlOut)[];
  error: CellError | null;
  /** Python was restarted by this run (%pip), which cleared every variable. */
  restarted?: boolean;
};

export type VizType = "bar" | "line" | "area" | "pie" | "scatter" | "counter";
export type Aggregation = "sum" | "avg" | "count" | "min" | "max" | "none";
export type Stacking = "" | "stack" | "percent";

/** A saved chart over one table output of a cell. `table` is the index into the cell's output items. */
export type Viz = {
  id: string;
  name: string;
  table: number;
  type: VizType;
  x: string | null;
  y: { column: string; agg: Aggregation }[];
  group: string | null;
  horizontal: boolean;
  stacking: Stacking;
  palette: string;
  labels: boolean;
  xTitle: string;
  yTitle: string;
  nullAs: "zero" | "skip";
};

export type CellLanguage = "python" | "sql" | "markdown";
export type NotebookCell = {
  id: string;
  language: CellLanguage;
  source: string;
  output: CellOutput | null;
  title?: string;
  collapsed?: boolean;
  skip?: boolean;
  views?: Viz[];
};

export type WidgetType = "text" | "dropdown" | "combobox" | "multiselect";
export type NotebookWidget = { name: string; type: WidgetType; default: string; choices: string[] | null; label: string | null; value: string };
export type NotebookComment = { id: string; cell_id: string; text: string; author: string; created_at: number; resolved: boolean };
/** `palette` is the notebook-wide chart palette id; charts whose own palette is "default" use it. Absent follows the theme. */
export type NotebookContent = { language: "python" | "sql"; cells: NotebookCell[]; widgets?: NotebookWidget[]; palette?: string };

export type VersionInfo = { id: number; created_at: number; label: string | null; size: number };

export const nodeHref = (n: { id: string; kind: NodeKind }): string => fileUrl(n);
