// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fingerprint, RefreshCw, ScrollText, Waypoints } from "lucide-react";
import { useRef, useState } from "react";
import { api, ApiError } from "@/app/lib";
import { Badge, Button, EmptyState, Field, IconButton, Input, toast } from "@/components/shell";
import type { Telemetry } from "./types";
import { Card, CopyButton, Fact } from "./ui";
import { usePolling } from "./usePolling";

const SOURCE: Record<Telemetry["source"], string> = {
  setting: "Set on this page",
  env: "Environment variable (OTEL_EXPORTER_OTLP_ENDPOINT or LAKEHOUSE_OTLP_ENDPOINT)",
  none: "Not configured",
};

export function TelemetryTab({ access }: { access: boolean | undefined }) {
  const canEdit = access === true;
  const read = usePolling<Telemetry>("/api/ops/telemetry", 0);
  const [endpoint, setEndpoint] = useState<string | null>(null);
  const [ratio, setRatio] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false); // a second click lands before the button re-renders as disabled
  const [problem, setProblem] = useState<string | null>(null);
  const info = read.data;

  if (!info) {
    return read.error
      ? <EmptyState compact title="Could not load the telemetry settings" description={read.error.message} action={<Button onClick={read.refresh}>Try again</Button>} />
      : (
        <div className="grid items-start gap-3 lg:grid-cols-2" role="status" aria-label="Loading telemetry settings">
          <Card title="Trace export" icon={<Waypoints />} hue="cyan" loading><span /></Card>
          <Card title="This request" icon={<Fingerprint />} hue="violet" loading><span /></Card>
        </div>
      );
  }

  const shownEndpoint = endpoint ?? info.endpoint;
  const shownRatio = ratio ?? String(info.sample_ratio);
  const parsedRatio = Number(shownRatio);
  const ratioOk = shownRatio.trim() !== "" && parsedRatio >= 0 && parsedRatio <= 1;
  const dirty = endpoint !== null || ratio !== null;

  const save = async (body: { endpoint?: string; sample_ratio?: number }, done: string) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setSaving(true);
    setProblem(null);
    try {
      read.mutate(await api<Telemetry>("/api/ops/telemetry", { method: "PUT", quiet: true, body: JSON.stringify(body) }));
      setEndpoint(null);
      setRatio(null);
      toast.success(done);
    } catch (e) {
      setProblem(e instanceof ApiError ? e.message : "The settings could not be saved.");
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };
  const submit = () => void save({ ...(endpoint !== null ? { endpoint: endpoint.trim() } : null), ...(ratio !== null ? { sample_ratio: parsedRatio } : null) }, "Telemetry settings saved");

  return (
    <div className="grid items-start gap-3 lg:grid-cols-2">
      <Card title="Trace export" icon={<Waypoints />} hue="cyan" note="Send request and statement traces to an OpenTelemetry collector over OTLP/HTTP. Changes apply at once, no restart.">
        <div className="mb-3 text-[13px]">
          <Fact label="Status">{info.enabled ? <Badge tone="ok" dot>Exporting</Badge> : <Badge tone="neutral">Off</Badge>}</Fact>
          <Fact label="Endpoint">{info.endpoint ? <code className="break-all font-mono text-[12px]">{info.endpoint}</code> : "None"}</Fact>
          <Fact label="Comes from">{info.source === "setting" && !info.endpoint ? "Turned off on this page" : SOURCE[info.source]}</Fact>
          <Fact label="Sampling">{`${Math.round(info.sample_ratio * 100)}% of requests`}</Fact>
        </div>
        {info.last_error && <p role="alert" className="mb-3 break-words rounded-md border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[13px] text-[var(--err)]">Last export error: {info.last_error}</p>}
        {canEdit ? (
          <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); if (dirty && ratioOk) submit(); }}>
            <Field label="Collector endpoint" hint="For example http://localhost:4318. Leave it empty to turn export off, even when the environment variable is set.">
              <Input value={shownEndpoint} placeholder="http://localhost:4318" spellCheck={false} maxLength={500} wrapperClassName="w-full" onChange={(e) => setEndpoint(e.target.value)} />
            </Field>
            <Field label="Sampling ratio" hint="From 0 (no traces) to 1 (every request).">
              <Input type="number" min={0} max={1} step={0.05} value={shownRatio} invalid={!ratioOk} wrapperClassName="w-[140px]" onChange={(e) => setRatio(e.target.value)} />
            </Field>
            {problem && <p role="alert" className="rounded-md border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[13px] text-[var(--err)]">{problem}</p>}
            <div className="flex items-center gap-2">
              <Button type="submit" variant="primary" loading={saving} disabled={!dirty || !ratioOk}>Save</Button>
              <Button disabled={saving || (!info.enabled && info.source !== "setting")} onClick={() => void save({ endpoint: "" }, "Trace export turned off")}>Turn export off</Button>
            </div>
          </form>
        ) : access === false && <p className="text-[var(--muted)]">Only people with the admin.manage permission can change the export settings.</p>}
      </Card>

      <div className="flex min-w-0 flex-col gap-3">
        <Card title="This request" icon={<Fingerprint />} hue="violet" note="Every API response carries an X-Trace-Id header with the id of its trace.">
          <div className="flex items-center gap-2 rounded-md border border-[var(--line)] bg-[var(--bg)] px-3 py-2">
            <code className="min-w-0 flex-1 break-all font-mono text-[13px]">{info.trace_id ?? "No trace id"}</code>
            {info.trace_id && <CopyButton text={info.trace_id} what="Trace id" />}
            <IconButton size="sm" label="Read again for a new trace id" icon={<RefreshCw />} onClick={read.refresh} />
          </div>
          <p className="mt-3 text-[13px] text-[var(--muted)]">
            Quote the id from an error message or from the {info.header} header when you report a problem. It is also stored on audit rows and printed on log lines, so one id follows a request from the browser to the log. With export on, it is the trace id in your collector.
          </p>
        </Card>
        <Card title="Log format" icon={<ScrollText />} hue="amber" note="Set by the environment variable LAKEHOUSE_LOG_FORMAT when the server starts.">
          <Fact label="Current format"><Badge tone={info.log_format === "json" ? "info" : "neutral"}>{info.log_format}</Badge></Fact>
          <p className="mt-2 text-[13px] text-[var(--muted)]">
            Set LAKEHOUSE_LOG_FORMAT=json to write one JSON object per log line, with request_id, trace_id and the workspace name. Any other value keeps plain text.
          </p>
        </Card>
      </div>
    </div>
  );
}
