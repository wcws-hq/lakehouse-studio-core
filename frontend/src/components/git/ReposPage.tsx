// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSearchParams } from "next/navigation";
import RepoList from "./RepoList";
import RepoView from "./RepoView";
import type { RepoTab } from "./ctx";

const TABS: RepoTab[] = ["changes", "history", "files", "webhooks"];

/** /workspace/repos: the list of Git folders, or one repository when ?repo=<id> is set (tab=changes|history|files|webhooks). */
export default function ReposPage() {
  const params = useSearchParams();
  const repo = params.get("repo");
  if (repo) {
    const t = params.get("tab") as RepoTab | null;
    return <RepoView key={repo} id={repo} tab={t && TABS.includes(t) ? t : "changes"} />;
  }
  return <RepoList key={params.get("tab") ?? "repos"} section={params.get("tab") === "credentials" ? "credentials" : "repos"} openNew={params.get("new") === "1"} />;
}
