// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Copy } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, Spinner, copyText } from "@/components/shell";
import type { CheckResult, Pool, PlanResult, TaskYaml } from "./types";
import { errText, useLoad } from "./useLoad";

function YamlBlock({ title, text }: { title: string; text: string }) {
  return (
    <div>
      <div className="mb-1 flex items-center gap-1">
        <span className="font-semibold">{title}</span>
        <IconButton label={`Copy ${title}`} icon={<Copy />} size="sm" onClick={() => void copyText(text, "YAML")} />
      </div>
      <pre className="max-h-[320px] overflow-auto rounded border border-[var(--border)] p-3 font-mono text-[12px] leading-[18px]">{text}</pre>
    </div>
  );
}

export default function SkyTab({ pool }: { pool: Pool }) {
  const yaml = useLoad<TaskYaml>(`/api/serverless/pools/${pool.id}/task-yaml`);
  const [check, setCheck] = useState<{ running: boolean; result?: CheckResult; error?: string } | null>(null);
  const [plan, setPlan] = useState<{ running: boolean; result?: PlanResult; error?: string } | null>(null);

  const runCheck = async () => {
    setCheck({ running: true });
    try {
      setCheck({ running: false, result: await api<CheckResult>(`/api/serverless/pools/${pool.id}/check`, { method: "POST", quiet: true }) });
    } catch (e) {
      setCheck({ running: false, error: errText(e) });
    }
  };
  const runPlan = async () => {
    setPlan({ running: true });
    try {
      setPlan({ running: false, result: await api<PlanResult>(`/api/serverless/pools/${pool.id}/plan`, { method: "POST", quiet: true }) });
    } catch (e) {
      setPlan({ running: false, error: errText(e) });
    }
  };

  return (
    <div className="flex flex-col gap-5 pt-4">
      <p className="max-w-[760px] text-[var(--muted)]">
        Cloud pools launch clusters with SkyPilot. The credentials of the connection are written to disk only while a SkyPilot call runs and are removed afterwards.
      </p>

      <section className="flex flex-col gap-2">
        <div className="flex items-center gap-3">
          <Button onClick={runCheck} loading={check?.running}>Check credentials</Button>
          {check?.result && <Badge tone={check.result.enabled ? "ok" : "err"} dot>{check.result.enabled ? "Enabled" : "Disabled"}</Badge>}
          {check?.running && <span className="inline-flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Running sky check, this can take a few minutes.</span>}
        </div>
        {check?.result?.reason && <div className={check.result.enabled ? "text-[var(--muted)]" : "text-[var(--err)]"}>{check.result.reason}</div>}
        {check?.error && <div role="alert" className="text-[var(--err)]">{check.error}</div>}
      </section>

      <section className="flex flex-col gap-2">
        <div className="flex items-center gap-3">
          <Button onClick={runPlan} loading={plan?.running}>Dry run plan</Button>
          {plan?.result && <Badge tone={plan.result.ok ? "ok" : "err"} dot>{plan.result.ok ? "Plan ok" : `Failed (exit code ${plan.result.exit_code})`}</Badge>}
          {plan?.running && <span className="inline-flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Running sky launch --dryrun. Nothing is created.</span>}
        </div>
        {plan?.result && <pre aria-label="Dry run output" className="max-h-[320px] overflow-auto whitespace-pre-wrap rounded border border-[var(--border)] p-3 font-mono text-[12px] leading-[18px]">{plan.result.output || "The dry run printed no output."}</pre>}
        {plan?.error && <div role="alert" className="text-[var(--err)]">{plan.error}</div>}
      </section>

      {yaml.error && <div role="alert" className="text-[var(--err)]">{yaml.error}</div>}
      {!yaml.data && !yaml.error && <Spinner size={18} />}
      {yaml.data && (
        <section className="flex flex-col gap-4">
          <p className="text-[var(--muted)]">Infrastructure: {yaml.data.infra}</p>
          <YamlBlock title="Provision task YAML" text={yaml.data.provision} />
          <YamlBlock title="Run task YAML" text={yaml.data.run} />
        </section>
      )}
    </div>
  );
}
