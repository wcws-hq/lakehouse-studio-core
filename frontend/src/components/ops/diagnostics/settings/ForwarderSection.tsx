// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Send } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Input, Select } from "@/components/shell";
import { MANAGE_HINT, dx, useBusy } from "../api";
import type { ForwarderTest, Settings } from "../types";
import { GatedButton, Section } from "../ui";
import { Row, Switch, type SectionProps } from "./fields";

const LEVELS = [{ value: "error", label: "Errors only" }, { value: "warning", label: "Warnings and errors" }];

type Props = SectionProps & { saved: Settings["forwarder"]; dirty: boolean };

/** Optional copy of new errors to a Sentry or GlitchTip compatible server. The DSN is write-only: the server never sends it back, only a masked hint. */
export function ForwarderSection({ d, set, errors, ro, saved, dirty }: Props) {
  const f = d.forwarder;
  const { busy, run } = useBusy();
  const [test, setTest] = useState<ForwarderTest | null>(null);
  const pendingClear = f.dsn === "";
  const typed = f.dsn !== null && f.dsn !== "";
  const runTest = () => run(async () => { setTest(await dx.testForwarder()); });
  return (
    <Section title="Forwarder" note="Send a copy of new issues to a Sentry or GlitchTip compatible server. Off by default; nothing leaves this server until you turn it on and save a DSN.">
      <Switch label="Forward issues" checked={f.enabled} onChange={(v) => set((x) => { x.forwarder.enabled = v; })} disabled={ro} error={errors["forwarder.enabled"]} />
      <Row label="Minimum level" error={errors["forwarder.min_level"]}>
        <Select aria-label="Minimum level to forward" value={f.min_level} onChange={(v) => set((x) => { x.forwarder.min_level = v; })} options={LEVELS} disabled={ro} />
      </Row>
      <Row label="DSN" htmlFor="diag-dsn" error={errors["forwarder.dsn"]} hint={<>Write-only: once saved it is never shown again.{saved.dsn_set && saved.dsn_hint ? <> Saved: <span className="mono">{saved.dsn_hint}</span></> : null}</>}>
        <div className="space-y-2">
          <Input id="diag-dsn" type="password" autoComplete="new-password" spellCheck={false} disabled={ro} value={typed ? f.dsn ?? "" : ""} invalid={!!errors["forwarder.dsn"]}
            placeholder={pendingClear ? "Will be removed when you save" : saved.dsn_set ? "Saved. Type to replace" : "https://key@host/1"} wrapperClassName="w-full md:w-[320px]" className="mono"
            onChange={(e) => set((x) => { x.forwarder.dsn = e.target.value === "" ? null : e.target.value; })} />
          <div className="flex flex-wrap items-center gap-2 md:justify-end">
            <Badge tone={saved.dsn_set ? "ok" : "neutral"} dot>{saved.dsn_set ? "DSN set" : "No DSN"}</Badge>
            {pendingClear && <Badge tone="warn">Clear pending</Badge>}
            <Button size="sm" disabled={ro || (!saved.dsn_set && !typed) || pendingClear} onClick={() => set((x) => { x.forwarder.dsn = ""; })}>Clear</Button>
            {pendingClear && <Button size="sm" variant="ghost" onClick={() => set((x) => { x.forwarder.dsn = null; })}>Keep it</Button>}
          </div>
        </div>
      </Row>
      <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-[var(--divider)] pt-4">
        <GatedButton allowed={!ro} hint={MANAGE_HINT}>
          <Button icon={<Send />} loading={busy} disabled={ro || dirty || !saved.dsn_set} onClick={() => void runTest()}>Send test event</Button>
        </GatedButton>
        {dirty && <span className="text-[12px] text-[var(--muted)]">Save your changes first: the test uses the saved DSN.</span>}
        {!dirty && !saved.dsn_set && <span className="text-[12px] text-[var(--muted)]">Save a DSN to test it.</span>}
      </div>
      {test && <p role="status" className={test.ok ? "mt-2 text-[13px] text-[var(--ok)]" : "mt-2 text-[13px] text-[var(--err)]"}>{test.ok ? "Test event sent." : "Test event failed."} {test.detail}</p>}
    </Section>
  );
}
