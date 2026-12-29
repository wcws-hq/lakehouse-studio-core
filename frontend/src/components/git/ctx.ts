// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Repo, Status } from "./types";

export type RepoTab = "changes" | "history" | "files" | "webhooks";

/** What the tabs of one repository share: the repo record, its latest status and the ways to change it. */
export type RepoCtx = {
  id: string;
  repo: Repo;
  /** Null only until the first status has loaded. */
  status: Status | null;
  /** Use the status returned by a git operation instead of waiting for a refetch. */
  setStatus: (s: Status) => void;
  /** Refetch status, branches and the repo record. */
  refresh: () => void;
  /** Whether the signed-in person holds catalog.write; every control that changes the repository is disabled without it (see GIT_WRITE_REASON). */
  canChange: boolean;
  goTab: (t: RepoTab) => void;
};
