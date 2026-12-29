// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, Select, Skeleton, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import TypedConfirm from "../TypedConfirm";
import { fromInputValue, toInputValue, utcText } from "./format";
import type { BackupList, RestoreJob } from "./types";

type Mode = "new_instance" | "in_place";
type TargetType = "time" | "backup" | "latest";
const NAME_PREFIX = "postgres-";
const NAME_PATTERN = /^[a-z][a-z0-9]{0,23}(-[a-z0-9]{1,24}){0,2}$/;
const TARGET_OPTIONS = [
  { value: "time", label: "A point in time", description: "The data as it was at a moment you choose" },
  { value: "backup", label: "A backup", description: "The data as it was when that backup finished" },
  { value: "latest", label: "The latest archived data", description: "Everything up to the newest WAL in the repository" },
];

/** "Restore to a point in time". Restores to a new instance by default; replacing this instance is a separate choice that needs its name typed. */
export default function RestoreDialog({ onStarted, onClose }: { onStarted: (job: RestoreJob) => void; onClose: () => void }) {
  const lb = useInstance();
  const list = useFetch<BackupList>(`/api/lakebase/${lb.ref}/backups/list`);
  const [mode, setMode] = useState<Mode>("new_instance");
  const [targetType, setTargetType] = useState<TargetType>("time");
  const [time, setTime] = useState("");
  const [label, setLabel] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const inflight = useRef(false);
  const requestKey = useRef(crypto.randomUUID());
  const range = list.data?.window;
  const nameOk = NAME_PATTERN.test(name);
  const earliestMs = range?.earliest ? Date.parse(range.earliest) : NaN;
  const latestMs = range?.latest ? Date.parse(range.latest) : NaN;
  const timeWindow = latestMs > earliestMs; // false for a quiet database: no change reached the archive after the oldest backup
  const pickedMs = time ? Date.parse(fromInputValue(time)) : NaN;
  const timeOk = timeWindow && pickedMs > earliestMs && pickedMs <= latestMs;
  const targetOk = targetType === "latest" || (targetType === "time" ? timeOk : label !== "");
  const ready = targetOk && (mode === "in_place" || nameOk) && !!range?.earliest;

  const submit = async (confirm?: string) => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      const out = await api<{ job: RestoreJob }>(`/api/lakebase/${lb.ref}/backups/restore`, {
        method: "POST",
        body: JSON.stringify({
          mode, target_type: targetType, target: targetType === "time" ? fromInputValue(time) : targetType === "backup" ? label : null,
          name: mode === "new_instance" ? name : null, confirm: confirm ?? null, request_key: requestKey.current,
        }),
      });
      toast.success(mode === "new_instance" ? `Restoring to ${NAME_PREFIX}${name}` : "Restoring this instance");
      lb.reload();
      onStarted(out.job);
    } finally {
      inflight.current = false;
      setBusy(false);
    }
  };

  const go = () => (mode === "in_place" ? setConfirming(true) : submit().catch((e) => toast.error(e)));

  if (confirming) {
    return (
      <TypedConfirm title={`Replace ${lb.instance?.label ?? lb.id}`} expected={lb.id} confirmLabel="Replace data" onClose={() => setConfirming(false)} onConfirm={(typed) => submit(typed)}>
        <div className="flex flex-col gap-3">
          <p>The data of this instance is replaced with the data as it was at the chosen target. Anything written after that is lost, and every open connection is dropped.</p>
          <Notice tone="info">A safety backup of the current data is taken first and listed in the history as pre-restore. If that backup fails, nothing is changed.</Notice>
        </div>
      </TypedConfirm>
    );
  }

  return (
    <Dialog title="Restore to a point in time" description={`From the backups of ${lb.instance?.label ?? lb.id}`} width={600} onClose={busy ? () => undefined : onClose} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant={mode === "in_place" ? "danger" : "primary"} loading={busy} disabled={!ready} onClick={go}>{mode === "in_place" ? "Continue" : "Restore to a new instance"}</Button></>}>
      <div className="flex flex-col gap-4">
        <FetchNotice error={list.error} stale={false} what="the backups" onRetry={list.reload} />
        {!list.data && !list.error && <div role="status" aria-label="Loading" className="flex flex-col gap-2"><Skeleton className="h-8 w-full" /><Skeleton className="h-8 w-full" /></div>}
        {list.data && !range?.earliest && <Notice tone="warn">There is no finished backup yet. Run a backup first; a restore starts from one.</Notice>}
        <Field label="Restore to">
          <Select aria-label="Restore target" value={targetType} onChange={(v) => setTargetType(v as TargetType)} options={TARGET_OPTIONS} />
        </Field>
        {targetType === "time" && (timeWindow
          ? (
            <Field label="Date and time (UTC)" error={time !== "" && !timeOk ? `Pick a time between ${utcText(range?.earliest)} and ${utcText(range?.latest)}.` : undefined}
              hint={`Possible from ${utcText(range?.earliest)} to ${utcText(range?.latest)}, just before the last change in the archived WAL. The end moves forward as changes reach the archive. For anything newer choose "The latest archived data".`}>
              <Input type="datetime-local" step={1} value={time} min={toInputValue(range?.earliest)} max={toInputValue(range?.latest)} onChange={(e) => setTime(e.target.value)} aria-label="Restore time in UTC" />
            </Field>
          )
          : range?.earliest && (
            <Notice tone="info">
              <div className="flex items-center gap-3">
                <span className="flex-1">{range.latest ? "No change reached the archive after the oldest backup finished, so there is no time to pick yet." : range.latest_note ?? "No time can be picked yet."} Restore a backup, or the latest archived data.</span>
                <Button size="sm" onClick={() => setTargetType("latest")}>Restore to the latest</Button>
              </div>
            </Notice>
          ))}
        {targetType === "backup" && (
          <Field label="Backup">
            <Select aria-label="Backup" value={label} onChange={setLabel} placeholder="Choose a backup"
              options={(list.data?.backups ?? []).filter((b) => !b.error).map((b) => ({ value: b.label, label: b.label, description: `${b.type} finished ${utcText(b.finished_at)}` }))} />
          </Field>
        )}
        <Field label="What happens">
          <Select aria-label="Restore mode" value={mode} onChange={(v) => setMode(v as Mode)} options={[
            { value: "new_instance", label: "Create a new instance (recommended)", description: "This instance is not touched" },
            { value: "in_place", label: "Replace this instance", description: "Its current data is overwritten" },
          ]} />
        </Field>
        {mode === "new_instance" && (
          <Field label="Name of the new instance" required error={name !== "" && !nameOk ? "Use lower-case letters and digits, with single dashes between parts." : undefined}
            hint={name !== "" && nameOk ? `It will be called ${NAME_PREFIX}${name}. It gets its own port and admin password and never writes into this repository.` : "For example before-incident"}>
            <Input value={name} onChange={(e) => setName(e.target.value.toLowerCase())} leading={<span className="mono text-[12px]">{NAME_PREFIX}</span>} autoComplete="off" spellCheck={false} aria-label="New instance name" />
          </Field>
        )}
        {mode === "in_place" && <Notice tone="warn">This replaces the data of {lb.instance?.label ?? lb.id}. A safety backup is taken first, and you will be asked to type the instance name.</Notice>}
      </div>
    </Dialog>
  );
}
