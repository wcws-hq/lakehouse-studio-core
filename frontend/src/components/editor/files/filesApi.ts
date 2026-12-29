// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from "@/app/lib";
import type { FileItem, FileKind, FileRef } from "../types";

/** Alias of the caller's own home folder in requests. Responses carry its real id (`home-...`). */
export const HOME_ID = "home";
/** The root that only holds one folder per cloned repository; items cannot be moved or copied into it. */
export const GIT_ID = "git-folders";
/** The root that holds one home folder per person; nothing is filed in it directly. */
export const USERS_ID = "users";

type Crumb = { id: string; name: string };
export type FolderRow = { id: string; parent_id: string | null; name: string };
export type DetailedItem = FileItem & { breadcrumb: Crumb[] };
export type FolderListing = { folder: (FileItem & { breadcrumb: Crumb[] }) | null; items: FileItem[] };

const post = (body?: unknown): RequestInit => ({ method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
const patch = (body: unknown): RequestInit => ({ method: "PATCH", body: JSON.stringify(body) });

const itemPath = (r: FileRef) => `/api/workspace/items/${r.kind}/${encodeURIComponent(r.id)}`;

export const getItem = (r: FileRef) => api<DetailedItem>(itemPath(r));
/** `inline`: the caller shows a failure itself (the name dialog does), so the default error toast stays off. */
export const patchItem = (r: FileRef, body: { name?: string; parent_id?: string; starred?: boolean }, inline = false) => api<FileItem>(itemPath(r), { ...patch(body), quiet: inline });
export const cloneItem = (r: FileRef, body: { name: string; parent_id: string }) => api<FileItem>(`${itemPath(r)}/clone`, post(body));
export const trashItem = (r: FileRef) => api<FileItem>(`${itemPath(r)}/trash`, post());
export const restoreItem = (r: FileRef) => api<FileItem>(`${itemPath(r)}/restore`, post());

export const folderTree = () => api<{ folders: FolderRow[] }>("/api/workspace/tree").then((r) => r.folders);

type ListParams = { view: "folder" | "favorites" | "trash"; parent?: string; q?: string; kind?: string; recursive?: boolean };

export function listItems(p: ListParams): Promise<FolderListing> {
  const qs = new URLSearchParams({ view: p.view });
  if (p.view === "folder" && p.parent) qs.set("parent", p.parent);
  if (p.q) qs.set("q", p.q);
  if (p.kind) qs.set("kind", p.kind);
  if (p.recursive) qs.set("recursive", "true");
  return api<FolderListing>(`/api/workspace/nodes?${qs}`);
}

export const createFolder = (parentId: string, name: string) =>
  api<FileItem>("/api/workspace/nodes", { ...post({ parent_id: parentId, name, kind: "folder" satisfies FileKind }), quiet: true }); // the name dialog shows the failure inline

export const createNotebook = (parentId: string, name: string) =>
  api<FileItem>("/api/workspace/nodes", post({ parent_id: parentId, name, kind: "notebook" satisfies FileKind }));

export const emptyTrash = () => api<unknown>("/api/workspace/trash", { method: "DELETE" });

/** Whether trash and restore exist for the kind (visual data prep flows are deleted from their own page). */
export const canTrash = (kind: FileKind) => kind !== "prep";
