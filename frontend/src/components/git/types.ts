// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

type Provider = { id: string; label: string; host: string; help: string };
export type AuthType = "token" | "ssh";
export type Meta = { providers: Provider[]; auth_types: AuthType[] };

export type Credential = {
  id: string;
  name: string;
  provider: string;
  auth_type: AuthType;
  username: string | null;
  host: string | null;
  known_host: string | null;
  owner: string;
  shared: boolean;
  created_at: number;
  secret: { set: boolean; hint: string; reference?: string | null };
};

export type Repo = {
  id: string;
  name: string;
  url: string;
  credential_id: string | null;
  credential_name: string | null;
  default_branch: string;
  folder_id: string;
  owner: string;
  created_at: number;
  last_fetch_at: number | null;
  webhook_secret_hint: string;
  branch: string | null;
  detached: boolean;
  changed: number;
  ahead: number;
  behind: number;
  upstream: string | null;
  conflicts: number;
  missing: boolean;
};

export type FileChange = {
  path: string;
  orig_path?: string | null;
  index: string;
  worktree: string;
  staged: boolean;
  unstaged: boolean;
  untracked: boolean;
  conflict: boolean;
};

export type Status = {
  branch: string | null;
  head: string;
  upstream: string | null;
  ahead: number;
  behind: number;
  detached: boolean;
  files: FileChange[];
  merging: { sha: string; name: string; message?: string } | null;
  clean: boolean;
};

export type Branches = { current: string | null; local: { name: string; sha: string; upstream: string | null; current: boolean }[]; remote: string[] };

export type MergeResult = { merged: boolean; conflicts: string[]; message: string; status: Status };

export type Commit = { sha: string; short: string; author: string; email: string; date: string; subject: string; parents: string[]; refs: string[]; pushed: boolean | null };
export type CommitFile = { path: string; old_path: string | null; status: "A" | "M" | "D" | "R"; additions: number; deletions: number };
export type CommitDetail = Commit & { body: string; files: CommitFile[] };

export type TreeItem = { name: string; path: string; type: "dir" | "file"; size: number };
export type FileContent = { path: string; binary: boolean; too_large: boolean; size: number; content: string; notebook?: boolean };

export type DiffData = { path: string; binary: boolean; too_large: boolean; original: string; modified: string; labels: [string, string]; added?: boolean; deleted?: boolean };
export type ConflictData = { path: string; base: string; ours: string; theirs: string; result: string; ours_label: string; theirs_label: string; ours_missing: boolean; theirs_missing: boolean };

export type WebhookInfo = { secret_hint: string; urls: Record<"github" | "gitlab" | "generic", string>; headers: Record<"github" | "gitlab" | "generic", string> };
export type Delivery = {
  id: number;
  repo_id: string;
  provider: string;
  delivery_id: string | null;
  received_at: number;
  event: string | null;
  branch: string | null;
  sha: string | null;
  pusher: string | null;
  outcome: "accepted" | "ignored" | "rejected" | "replay";
  detail: string | null;
  runs: number[];
};
export type Trigger = { id: number; repo_id: string; repo_name?: string; job_id: number; job_name: string; branches: string[]; enabled: boolean };
export type JobOption = { id: number; name: string };

export type NodeLink = { repo_id: string; repo_name: string; path: string; format: string; branch: string | null; changed: boolean; staged: boolean; conflict: boolean; ahead: number; behind: number; total_changed: number };
