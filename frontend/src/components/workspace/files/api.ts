// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { API, api, responseError } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import type { Crumb, WsNode } from "../types";

/** The ceilings of workspace files (GET /api/workspace/files/limits). */
export type FileLimits = {
  max_file_bytes: number;
  editor_max_bytes: number;
  upload_max_files: number;
  upload_max_bytes: number;
  snapshot_max_files: number;
  snapshot_max_bytes: number;
};

/** Used until the server answers, so a drop is checked from the first moment; the server's numbers replace it. */
export const DEFAULT_LIMITS: FileLimits = {
  max_file_bytes: 50 * 1024 * 1024, editor_max_bytes: 2 * 1024 * 1024, upload_max_files: 200, upload_max_bytes: 200 * 1024 * 1024,
  snapshot_max_files: 5000, snapshot_max_bytes: 500 * 1024 * 1024,
};

export const useFileLimits = (): FileLimits => useFetch<FileLimits>("/api/workspace/files/limits").data ?? DEFAULT_LIMITS;

export type FileDetails = WsNode & {
  breadcrumb: Crumb[];
  size: number;
  sha256: string;
  mime: string;
  text: boolean;
  /** Text that the editor opens: UTF-8 and within the editor limit. */
  editable: boolean;
  access: { can_edit: boolean; can_manage: boolean };
  /** Set when the file mirrors a file of a Git folder's working tree. */
  git: { repo_id: string; repo_name: string; path: string } | null;
};

export type FileText = { id: string; name: string; language: string | null; size: number; sha256: string; updated_at: number; content: string };
export type SavedText = { node: FileDetails; changed: boolean; sha256: string; updated_at: number };

export const fileDetails = (id: string) => api<FileDetails>(`/api/workspace/files/${encodeURIComponent(id)}`, { quiet: true });
export const fileText = (id: string) => api<FileText>(`/api/workspace/files/${encodeURIComponent(id)}/text`, { quiet: true });
export const saveFileText = (id: string, content: string, baseSha256: string | null) =>
  api<SavedText>(`/api/workspace/files/${encodeURIComponent(id)}/text`, { method: "PUT", body: JSON.stringify({ content, base_sha256: baseSha256 }), quiet: true });
export const createFile = (parentId: string, name: string) =>
  api<WsNode>("/api/workspace/files", { method: "POST", body: JSON.stringify({ parent_id: parentId, name, content: "" }), quiet: true });

/** Saves the content through the signed-in session as a browser download (the server sends it as an attachment). */
export async function downloadFile(n: { id: string; name: string }): Promise<void> {
  const res = await fetch(`${API}/api/workspace/files/${encodeURIComponent(n.id)}/download`, { credentials: "include" });
  if (!res.ok) throw await responseError(res);
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = n.name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
