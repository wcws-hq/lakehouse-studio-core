// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, Select, toast } from "@/components/shell";
import { send } from "../shared";

const DURATIONS = [
  { value: "1", label: "1 hour" }, { value: "6", label: "6 hours" }, { value: "24", label: "1 day" }, { value: "168", label: "7 days" }, { value: "forever", label: "Until I unmute it" },
];

/** Mute one metric of a monitor: anomalies are still recorded, but no notification is sent while it is muted. */
export function MuteDialog({ monitorId, metric, metricLabel, table, onClose, onDone }:
  { monitorId: number; metric: string; metricLabel: string; table: string; onClose: () => void; onDone: () => void }) {
  const [duration, setDuration] = useState("24");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      await send("POST", `/api/anomalies/monitors/${monitorId}/mute`, { metric, hours: duration === "forever" ? null : Number(duration), note });
      toast.success(`${metricLabel} muted`);
      onDone();
    } catch { /* api() already showed the server's message */ } finally { setBusy(false); }
  };
  return (
    <Dialog title="Mute metric" onClose={onClose} description={<><span className="mono">{table}</span>: {metricLabel}</>}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={save}>Mute</Button></>}>
      <div className="space-y-4">
        <Field label="Mute for"><Select value={duration} onChange={setDuration} options={DURATIONS} className="w-full" aria-label="Mute duration" /></Field>
        <Field label="Note (optional)" hint="Shown next to the mute, for example why the metric is expected to move."><Input value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} /></Field>
      </div>
    </Dialog>
  );
}
