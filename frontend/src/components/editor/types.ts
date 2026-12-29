// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type FileKind = "folder" | "query" | "alert" | "notebook" | "file" | "dashboard" | "prep";

/** A row of the workspace tree as served by /api/workspace/nodes and /api/workspace/items/{kind}/{id}. */
export type FileItem = {
  id: string;
  parent_id: string | null;
  name: string;
  kind: FileKind;
  language: string | null;
  owner: string;
  created_at: number | string;
  updated_at: number | string;
  starred: boolean;
  trashed_at: number | string | null;
  path: string;
  is_root: boolean;
  origin_path?: string;
};

export type FileRef = { kind: FileKind; id: string };
