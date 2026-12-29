// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { KeyRound, Play, RotateCcw, ScrollText, Square } from "lucide-react";
import { api } from "@/app/lib";
import { fmtTime, useFetch } from "@/components/admin/ui";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import Notice from "@/components/compute/Notice";
import FetchNotice from "../FetchNotice";
import { Panel, Rows } from "@/components/compute/ui";
import { Badge, Button, Dialog, Skeleton, toast, type BadgeTone } from "@/components/shell";
import type { DataApiState, DataApiStatus } from "./types";

const STATE: Record<DataApiState, { tone: BadgeTone; label: string }> = {
  running: { tone: "ok", label: "Running" },
  starting: { tone: "info", label: "Starting" },
  waiting_database: { tone: "warn", label: "Waiting for the instance" },
  error: { tone: "err", label: "Not running" },
  stopped: { tone: "warn", label: "Stopped" },
  disabled: { tone: "neutral", label: "Off" },
  missing_binary: { tone: "warn", label: "PostgREST not installed" },
};
const LOG_LINES = 200;
const MS_PER_SECOND = 1000;

function LogDialog({ lbRef, onClose }: { lbRef: string; onClose: () => void }) {
  const log = useFetch<{ lines: string[] }>(`/api/lakebase/${lbRef}/data-api/logs?lines=${LOG_LINES}`);
  return (
    <Dialog title="PostgREST log" width={860} onClose={onClose} description={`The last ${LOG_LINES} lines. Nothing secret is written to it.`}
      footer={<><Button onClick={log.reload}>Refresh</Button><Button onClick={onClose}>Close</Button></>}>
      {log.error ? <FetchNotice error={log.error} stale={false} what="the log" onRetry={log.reload} /> : !log.data ? <Skeleton className="h-40 w-full" /> : (
        <pre className="mono max-h-[420px] overflow-auto whitespace-pre-wrap break-all rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)] p-3 text-[12px] leading-[18px]">
          {log.data.lines.length ? log.data.lines.join("\n") : "The log is empty."}
        </pre>
      )}
    </Dialog>
  );
}

/** The Data API's state, and the buttons that change it: enable, disable, restart, rotate the secret, read the log. */
export default function StatePanel({ lbRef, status, instanceRunning, onChange }: { lbRef: string; status: DataApiStatus; instanceRunning: boolean; onChange: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"disable" | "rotate" | "log" | null>(null);
  const inflight = useRef(false);
  const s = STATE[status.state];
  const install = status.tool.install;

  const act = async (key: string, path: string, body: unknown, done: string) => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(key);
    try {
      await api(`/api/lakebase/${lbRef}/data-api/${path}`, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
      toast.success(done);
      onChange();
    } finally {
      inflight.current = false;
      setBusy(null);
    }
  };
  const run = (key: string, path: string, body: unknown, done: string) => act(key, path, body, done).catch(() => undefined); // api() already showed the failure

  return (
    <Panel title="Data API" description="A REST interface to the tables you choose, served by PostgREST. Everyone calls it through the workspace, as their own database role."
      actions={<Badge tone={s.tone} dot>{s.label}</Badge>}>
      <div className="flex flex-col gap-4">
        {!status.tool.found && (
          <Notice tone="warn">
            <p className="font-medium">PostgREST is not installed on this machine.</p>
            <p>It is the program that serves the Data API. Install it ({install.macos} on macOS), or on Ubuntu: {install.ubuntu}. {install.note} Then reload this page.</p>
          </Notice>
        )}
        {status.tool.found && !instanceRunning && !status.enabled && <Notice tone="info">Start the instance on the Overview tab before you turn the Data API on.</Notice>}
        {status.tool.found && status.enabled && status.state !== "running" && <Notice tone={status.state === "error" ? "err" : "warn"}>{status.detail}</Notice>}
        <Rows rows={[
          ["Address", <span key="a" className="mono">127.0.0.1:{status.port}</span>],
          ["Reached through", <span key="b" className="mono">{status.base_path}</span>],
          ["Database served", <span key="c" className="mono">{status.database}</span>],
          ["Process", status.pid ? <span key="d">Process {status.pid}, started {fmtTime(status.started_at ? new Date(status.started_at * MS_PER_SECOND).toISOString() : null)}</span> : "Not running"],
          ["Secret", <span key="e">Version {status.secret_version}{status.secret_rotated_at ? `, replaced ${fmtTime(status.secret_rotated_at)}` : ", never replaced"}</span>],
          ["Version", status.tool.version ? `PostgREST ${status.tool.version}` : "-"],
        ]} />
        <div className="flex flex-wrap gap-2">
          {!status.enabled
            ? <Button variant="primary" icon={<Play />} loading={busy === "enable"} disabled={!status.tool.found || !instanceRunning} onClick={() => void run("enable", "enable", undefined, "Data API is on")}>Turn on</Button>
            : <>
              <Button icon={<RotateCcw />} loading={busy === "restart"} onClick={() => void run("restart", "restart", undefined, "Data API restarted")}>Restart</Button>
              <Button icon={<KeyRound />} onClick={() => setDialog("rotate")}>Replace secret</Button>
              <Button variant="danger" icon={<Square />} onClick={() => setDialog("disable")}>Turn off</Button>
            </>}
          <Button icon={<ScrollText />} onClick={() => setDialog("log")}>View log</Button>
        </div>
      </div>
      {dialog === "disable" && (
        <ConfirmDialog title="Turn off the Data API" confirmLabel="Turn off" danger onClose={() => setDialog(null)}
          onConfirm={() => act("disable", "disable", undefined, "Data API is off")}>
          PostgREST stops and its database login is blocked. Every call to the API answers 503 until you turn it on again. Grants and policies stay in the database.
        </ConfirmDialog>
      )}
      {dialog === "rotate" && (
        <ConfirmDialog title="Replace the Data API secret" confirmLabel="Replace secret" danger onClose={() => setDialog(null)}
          onConfirm={() => act("rotate", "rotate-secret", { from_version: status.secret_version }, "Secret replaced")}>
          A new signing secret and a new database password are made and PostgREST restarts. Requests in flight may fail once. Calls through the workspace carry on as before.
          Anything that talked to PostgREST directly on its local port with an old token stops working.
        </ConfirmDialog>
      )}
      {dialog === "log" && <LogDialog lbRef={lbRef} onClose={() => setDialog(null)} />}
    </Panel>
  );
}
