// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import type { Repo } from "./types";
import { get, useLoad } from "./ui";

const GIT_FOLDERS_ID = "git-folders";

/** Workspace folder id to repository id for every Git folder, so folder links can open the repository page. */
export function useRepoFolders(tree: { id: string; parent_id: string | null }[]): Map<string, string> {
  const key = tree.filter((f) => f.parent_id === GIT_FOLDERS_ID).map((f) => f.id).sort().join(",");
  const repos = useLoad(`repo-folders:${key}`, () => get<{ items: Repo[] }>("/repos").then((r) => r.items), { enabled: key !== "" });
  return useMemo(() => new Map((repos.data ?? []).map((r) => [r.folder_id, r.id] as const)), [repos.data]);
}
