// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Download, Play, RefreshCw, Square } from "lucide-react";
import { Badge, Button, toast, type BadgeTone } from "@/components/shell";
import { setEngine } from "../api";
import { DetailCard, PanelCard } from "../kit";
import { ErrorBox, Loading, useAsync } from "../ui";
import { uc, type UcStatus } from "./api";

const TONE: Record<UcStatus["state"], BadgeTone> = { running: "ok", starting: "warn", installing: "warn", stopped: "neutral", not_installed: "neutral" };
const LABEL: Record<UcStatus["state"], string> = { running: "Running", starting: "Starting", installing: "Installing", stopped: "Stopped", not_installed: "Not installed" };
const DONE = { start: "Unity Catalog server started", stop: "Unity Catalog server stopped", install: "Unity Catalog server install started" } as const;

export default function ServerPanel() {
  const router = useRouter();
  const q = useAsync(() => uc<UcStatus>("/status"), "uc-status");
  const [busy, setBusy] = useState<"start" | "stop" | "install" | null>(null);
  const acting = useRef(false);
  const st = q.data;
  const transient = st?.state === "installing" || st?.state === "starting" || busy !== null;
  const reload = q.reload;

  useEffect(() => {
    if (!transient) return;
    const t = setInterval(reload, 2500);
    return () => clearInterval(t);
  }, [transient, reload]);

  async function act(kind: "start" | "stop" | "install") {
    if (acting.current) return;
    acting.current = true;
    setBusy(kind);
    try {
      await uc<UcStatus>(`/${kind}`, { method: "POST" });
      toast.success(DONE[kind]);
    } catch (e) {
      toast.error(e);
    } finally {
      acting.current = false;
      setBusy(null);
      reload();
    }
  }

  if (q.error) return <ErrorBox message={q.error} />;
  if (!st) return <Loading />;
  const startLabel = st.installed ? "Start" : "Install and start";
  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <Badge tone={TONE[st.state]} dot>{LABEL[st.state]}</Badge>
        <span className="text-[var(--muted)]">{st.detail}</span>
        <div className="ml-auto flex items-center gap-2">
          <Button icon={<RefreshCw />} loading={q.loading && !transient} onClick={reload}>Refresh</Button>
          {!st.installed && <Button icon={<Download />} loading={busy === "install" || st.state === "installing"} disabled={busy !== null || st.java_home === null} onClick={() => void act("install")}>Install only</Button>}
          {st.running ? (
            <>
              <Button onClick={() => { setEngine("uc"); router.push("/catalog"); }}>Browse in catalog</Button>
              {!st.metastore && <Button variant="danger" icon={<Square />} loading={busy === "stop"} disabled={busy !== null} onClick={() => void act("stop")}>Stop</Button>}
            </>
          ) : (
            <Button variant="primary" icon={<Play />} loading={busy === "start" || st.state === "starting"} disabled={busy !== null || st.state === "installing" || st.java_home === null} onClick={() => void act("start")}>{startLabel}</Button>
          )}
        </div>
      </div>
      {st.metastore && (
        <p className="mb-4 text-[var(--muted)]">
          This workspace uses the shared metastore <strong>{st.metastore.name}</strong>. Catalogs, tables and permissions here are shared with every workspace attached to it.
          Stopping it, changing it or attaching other workspaces is done in the <Link href={`/account/metastores/${st.metastore.id}`} className="text-[var(--link)] hover:underline">account console</Link>.
          You can still start it from here.
        </p>
      )}
      {st.install_error && st.state !== "running" && <div className="mb-4"><ErrorBox message={st.install_error} /></div>}
      {st.java_home === null && <div className="mb-4"><ErrorBox message="Java 17 or newer was not found. Install a JDK, for example brew install --cask temurin@17, then refresh." /></div>}
      {st.state === "installing" && <p className="mb-4 text-[var(--muted)]">Downloading the server from Maven Central. The first install takes about a minute.</p>}

      <DetailCard title={st.metastore ? "Shared metastore server" : "Server"} rows={[
        ...(st.metastore ? [["Metastore", st.metastore.name] as [string, string]] : []),
        ["Version", `Unity Catalog ${st.version}`],
        ["Address", <span key="a" className="mono">{st.url}</span>],
        ["REST API through this workspace", <span key="p" className="mono">/api/uc/&lt;catalogs|schemas|tables|volumes|functions|models|permissions&gt;</span>],
        ["Process", st.pid ? `pid ${st.pid}` : "Not running"],
        ["Java", st.java_home ? <span key="j" className="mono break-all">{st.java_home} (Java {st.java_major})</span> : "Not found"],
        ["Server state and managed files", <span key="d" className="mono break-all">{st.data_dir}</span>],
        ["Table storage", <span key="t" className="mono break-all">{st.tables_dir}</span>],
      ]} />
      {st.notes.map((n) => <p key={n} className="mb-4 text-[var(--muted)]">{n}</p>)}

      <PanelCard title="Server log">
        <pre className="mono max-h-[260px] overflow-auto p-3 text-[12px] leading-5">{st.log.length ? st.log.join("\n") : "No log output yet."}</pre>
      </PanelCard>
    </div>
  );
}
