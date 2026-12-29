// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { ExternalLink } from "lucide-react";
import { api } from "@/app/lib";
import { Input, Select } from "@/components/shell";
import { FormRow } from "./FormRow";
import { Segmented } from "./ui";
import type { GitSource } from "./types";

type Repo = { id: string; name: string; default_branch: string };
type Branches = { current: string; local: { name: string }[]; remote: string[] };

const PATH_HINT: Record<"dbt" | "sql" | "notebook", { label: string; placeholder: string; hint: string }> = {
  dbt: { label: "Project folder", placeholder: "analytics/dbt (blank for the repository root)", hint: "Folder that holds dbt_project.yml. A profiles.yml next to it is used when present, otherwise the workspace profile." },
  sql: { label: "SQL file", placeholder: "queries/report.sql", hint: "The file's text is the statement. The first result row becomes task values." },
  notebook: { label: "Notebook file", placeholder: "notebooks/etl.py", hint: "A .ipynb file, a Databricks source file or a percent format .py or .sql notebook." },
};

/** Where a dbt, SQL or notebook task keeps its code: this workspace, or a file or folder in a Git folder. */
export function GitSourceRows({ type, source, onChange }: { type: "dbt" | "sql" | "notebook"; source: GitSource | null | undefined; onChange: (s: GitSource | null) => void }) {
  const [repos, setRepos] = useState<Repo[] | null>(null);
  const [branches, setBranches] = useState<Branches | null>(null);
  const [error, setError] = useState<string | null>(null);
  const repoId = source?.repo_id;

  useEffect(() => {
    if (!source) return;
    let alive = true;
    api<{ items: Repo[] }>("/api/git/repos").then((r) => { if (alive) setRepos(r.items); }).catch((e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [!!source]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!repoId) return;
    let alive = true;
    api<Branches>(`/api/git/repos/${repoId}/branches`).then((b) => { if (alive) setBranches(b); }).catch(() => { if (alive) setBranches(null); });
    return () => { alive = false; };
  }, [repoId]);

  const text = PATH_HINT[type];
  const names = [...new Set([...(branches?.local.map((b) => b.name) ?? []), ...(branches?.remote ?? [])])];
  return (
    <>
      <FormRow label="Source" required>
        <Segmented<"workspace" | "git"> label="Source" value={source ? "git" : "workspace"}
          options={[{ value: "workspace", label: type === "notebook" ? "Workspace notebook" : type === "sql" ? "Statement" : "Workspace project" }, { value: "git", label: "Git folder" }]}
          onChange={(v) => onChange(v === "git" ? { type: "git", repo_id: "", branch: "", path: "" } : null)} />
      </FormRow>
      {source && (
        <>
          <FormRow label="Git folder" required hint="Each run checks the branch out into a clean worktree and records the commit on the run.">
            <Select<string> className="w-full" value={source.repo_id || null} placeholder={repos === null ? "Loading" : "Select a Git folder"}
              onChange={(id) => onChange({ ...source, repo_id: id, branch: repos?.find((r) => r.id === id)?.default_branch ?? "" })}
              options={(repos ?? []).map((r) => ({ value: r.id, label: r.name }))} />
            {repos?.length === 0 && <div className="mt-1 text-[12px] text-[var(--muted)]">There are no Git folders yet. <Link href="/workspace/repos?new=1" className="text-[var(--link)] hover:underline">Add one</Link>.</div>}
            {source.repo_id && (
              <Link href={`/workspace/repos?repo=${source.repo_id}`} className="mt-1 inline-flex items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
                Open Git folder <ExternalLink size={12} />
              </Link>
            )}
            {error && <div className="mt-1 text-[12px] text-[var(--err)]">{error}</div>}
          </FormRow>
          <FormRow label="Branch" required hint="A branch, tag or release name. A push webhook runs the pushed commit of its branch.">
            {names.length > 0 ? (
              <Select<string> className="w-full" value={source.branch || null} placeholder="Select a branch" onChange={(branch) => onChange({ ...source, branch })}
                options={(names.includes(source.branch) || !source.branch ? names : [source.branch, ...names]).map((n) => ({ value: n, label: n }))} />
            ) : <Input className="mono" wrapperClassName="w-full" value={source.branch} placeholder="main" onChange={(e) => onChange({ ...source, branch: e.target.value })} />}
          </FormRow>
          <FormRow label={text.label} required={type !== "dbt"} hint={text.hint}>
            <Input className="mono" wrapperClassName="w-full" value={source.path} placeholder={text.placeholder} onChange={(e) => onChange({ ...source, path: e.target.value })} />
          </FormRow>
        </>
      )}
    </>
  );
}
