// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { GitCommitHorizontal, Play, ScrollText, Server, Square, Terminal } from "lucide-react";
import { api } from "@/app/lib";
import { Button, toast } from "@/components/shell";
import { Card, CodeBlock, KeyValues, StatusDot, useFeatureStoreBlock, useFetch } from "../ui";
import type { Entity, FView, ServerStatus } from "./shared";

const MANAGE_ALL = "Starting the server, reading its log and re-applying the repository touch every feature view, so they need CAN_MANAGE on all of them. Workspace admins have it.";

export function ServerTab({ views, entities, onChanged }: { views: FView[]; entities: Entity[]; onChanged: () => void }) {
  const server = useFetch<ServerStatus>("/api/features/server", 3000);
  const canManage = server.data?.can_manage === true; // the log and the controls answer 403 without it, so nothing is requested or enabled until the status says so
  const blocked = useFeatureStoreBlock(); // starting the server and re-applying the repository run Feast: refused (403) without code.execute and catalog.write, and to a read-only role. Stopping needs neither
  const logs = useFetch<{ logs: string }>(canManage ? "/api/features/server/logs?lines=300" : null, 3000);
  const [busy, setBusy] = useState<"start" | "stop" | "apply" | null>(null);
  const [applyOut, setApplyOut] = useState<string | null>(null);
  const s = server.data;
  const sample = views[0];

  async function act(kind: "start" | "stop" | "apply") {
    setBusy(kind);
    try {
      if (kind === "apply") {
        setApplyOut((await api<{ output: string }>("/api/features/apply", { method: "POST" })).output);
        toast.success("Repository applied");
        onChanged();
      } else {
        await api<ServerStatus>(`/api/features/server/${kind}`, { method: "POST" });
        toast.success(kind === "start" ? "Feast server started" : "Feast server stopped");
      }
      server.reload(); logs.reload();
    } catch (e) { toast.error(e); }
    finally { setBusy(null); }
  }

  const joinKey = entities.find((e) => e.name === sample?.entity)?.join_key ?? sample?.key_column ?? "customer_id";
  const payload = JSON.stringify({ features: sample ? sample.feature_columns.slice(0, 2).map((f) => `${sample.name}:${f}`) : ["view:feature"], entities: { [joinKey]: [1, 2] } }, null, 2);

  return (
    <div className="space-y-4">
      <Card title="Feast server" icon={<Server />} hue="emerald">
        <div className="mb-4">
          <KeyValues rows={[
            ["Status", <StatusDot key="s" status={s?.running ? "running" : "stopped"} label={s ? (s.running ? "Running" : "Stopped") : "Checking..."} />],
            ["PID", s?.pid ?? "-"],
            ["URL", <span key="u" className="mono text-[12px]">{s?.url ?? "-"}</span>],
          ]} />
        </div>
        <div className="flex gap-2">
          <Button variant="primary" icon={<Play />} onClick={() => act("start")} loading={busy === "start"} disabled={busy !== null || !!s?.running || !canManage || blocked !== undefined} title={blocked ?? (s && !canManage ? MANAGE_ALL : undefined)}>Start</Button>
          <Button variant="danger" icon={<Square />} onClick={() => act("stop")} loading={busy === "stop"} disabled={busy !== null || !s?.running || !canManage} title={s && !canManage ? MANAGE_ALL : undefined}>Stop</Button>
        </div>
      </Card>
      <Card title="Server log" icon={<ScrollText />} hue="cyan">
        <CodeBlock maxHeight={320}>{s && !canManage ? MANAGE_ALL : logs.data?.logs || "The server has not written any log output."}</CodeBlock>
      </Card>
      <Card title="Request format" icon={<Terminal />} hue="blue">
        <p className="mb-2 text-[var(--muted)]">
          While the server runs, choose Feast server under Look up via on the Online lookup tab to send a request through it. The server only answers requests that carry a private access token generated at each start,
          which the platform adds itself, so a direct call from a terminal is refused with 401. The platform posts this body to {s?.url ?? "the server"}/get-online-features:
        </p>
        <CodeBlock maxHeight={220}>{payload}</CodeBlock>
      </Card>
      <Card title="Repository" icon={<GitCommitHorizontal />} hue="violet">
        <p className="mb-3 text-[var(--muted)]">Re-render the Feast repository from the stored definitions and run feast apply again.</p>
        <Button onClick={() => act("apply")} loading={busy === "apply"} disabled={busy !== null || !canManage || blocked !== undefined} title={blocked ?? (s && !canManage ? MANAGE_ALL : undefined)}>{busy === "apply" ? "Applying, 5 to 15 seconds" : "Re-apply repository"}</Button>
        {applyOut !== null && <div className="mt-3"><CodeBlock maxHeight={240}>{applyOut || "feast apply finished with no output."}</CodeBlock></div>}
      </Card>
    </div>
  );
}
