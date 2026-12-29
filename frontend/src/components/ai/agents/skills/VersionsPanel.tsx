// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Eye, History, RotateCcw } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, Skeleton, toast } from "@/components/shell";
import { ConfirmDialog, ErrorBox, useFetch } from "@/components/ml/ui";
import { Card, fmtDate } from "@/components/ai/gateway/ui";
import type { Skill, SkillVersion } from "./types";

const BLOCK = "overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3";

function VersionView({ name, version, onClose }: { name: string; version: number; onClose: () => void }) {
  const { data, error } = useFetch<Skill>(`/api/skills/${encodeURIComponent(name)}?version=${version}`);
  return (
    <Dialog title={`${name} v${version}`} width={720} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      {error && <ErrorBox>{error}</ErrorBox>}
      {!data && !error && <div className="space-y-3"><Skeleton className="h-4 w-1/3" /><Skeleton className="h-24 w-full" /></div>}
      {data && (
        <div className="space-y-4">
          <div><div className="mb-1 font-semibold">Description</div><div>{data.description || <span className="text-[var(--muted)]">None</span>}</div></div>
          <div><div className="mb-1 font-semibold">Instructions</div><pre className={`${BLOCK} max-h-60 whitespace-pre-wrap break-words text-[13px]`}>{data.instructions || "None"}</pre></div>
          <div>
            <div className="mb-1 font-semibold">Allowed tools</div>
            {data.allowed_tools.length ? <div className="flex flex-wrap gap-1.5">{data.allowed_tools.map((t) => <Badge key={t}><span className="mono">{t}</span></Badge>)}</div> : <span className="text-[var(--muted)]">None</span>}
          </div>
          <div>
            <div className="mb-1 font-semibold">Python module</div>
            {data.python_code ? <pre className={`${BLOCK} mono max-h-72 text-[12px] leading-5`}>{data.python_code}</pre> : <span className="text-[var(--muted)]">{data.code_hidden ? "Hidden from you" : "None"}</span>}
          </div>
        </div>
      )}
    </Dialog>
  );
}

/** Version history of a skill. Mount it with `key={latest version}` so it reloads after every save or restore. */
export default function VersionsPanel({ name, current, onRestored }: { name: string; current: number; onRestored: (s: Skill) => void }) {
  const { data, error } = useFetch<{ items: SkillVersion[] }>(`/api/skills/${encodeURIComponent(name)}/versions`);
  const [viewing, setViewing] = useState<number | null>(null);
  const [restoring, setRestoring] = useState<number | null>(null);

  return (
    <aside>
      <Card title="Versions" icon={<History />} hue="violet" flush>
        {error && <div className="p-3"><ErrorBox>{error}</ErrorBox></div>}
        {!data && !error && <div className="space-y-3 px-4 pb-4"><Skeleton className="h-10 w-full" /><Skeleton className="h-10 w-full" /></div>}
        {data && (
          <ul className="max-h-[560px] divide-y divide-[var(--divider)] overflow-auto">
            {data.items.map((v) => (
              <li key={v.version} className="px-4 py-2.5">
                <div className="flex items-center gap-2">
                  <span className="font-semibold">v{v.version}</span>
                  {v.version === current && <Badge tone="info">Latest</Badge>}
                  <span className="ml-auto text-[12px] text-[var(--muted)]">{v.tool_count} Python {v.tool_count === 1 ? "tool" : "tools"}</span>
                </div>
                <div className="text-[12px] text-[var(--muted)]">{fmtDate(v.updated_at)} by {v.updated_by}</div>
                {v.description && <div className="mt-0.5 truncate text-[12px]" title={v.description}>{v.description}</div>}
                <div className="mt-1.5 flex gap-2">
                  <Button size="sm" icon={<Eye />} onClick={() => setViewing(v.version)}>View</Button>
                  {v.version !== current && <Button size="sm" icon={<RotateCcw />} onClick={() => setRestoring(v.version)}>Restore</Button>}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      {viewing !== null && <VersionView name={name} version={viewing} onClose={() => setViewing(null)} />}
      {restoring !== null && (
        <ConfirmDialog title={`Restore v${restoring}`} confirmLabel="Restore" onCancel={() => setRestoring(null)}
          message={<>Save the content of version {restoring} as a new version of <strong>{name}</strong>. Unsaved edits in the editor are discarded.</>}
          onConfirm={async () => {
            const s = await api<Skill>(`/api/skills/${encodeURIComponent(name)}/versions/${restoring}/restore`, { method: "POST" });
            setRestoring(null);
            toast.success(`Restored as version ${s.version}`);
            onRestored(s);
          }} />
      )}
    </aside>
  );
}
