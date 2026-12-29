// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Section } from "../ui";
import { ChipEditor, NumberField, Row, Sub, Switch, type SectionProps } from "./fields";

const QUERY_KEY = /^[A-Za-z0-9_.-]{1,40}$/;

function checkStatus(v: string): string | null {
  const n = Number(v);
  return Number.isInteger(n) && n >= 400 && n <= 499 ? null : "Use a status from 400 to 499.";
}

export function CaptureSection({ d, set, errors, ro }: SectionProps) {
  const c = d.client;
  return (
    <Section title="Capture" note="What the browser and the server record as errors.">
      <Switch label="Diagnostics" hint="The master switch. Off stops all capture: errors, requests and reports." checked={d.enabled} onChange={(v) => set((x) => { x.enabled = v; })} disabled={ro} error={errors.enabled} />
      <Switch label="Browser capture" hint="Errors and signals sent by the app running in people's browsers." checked={c.enabled} onChange={(v) => set((x) => { x.client.enabled = v; })} disabled={ro} error={errors["client.enabled"]} />
      <Switch label="Signed-out pages" hint="Accept error reports from the sign-in and public pages, which are limited to crashes and blocked content." checked={c.anonymous} onChange={(v) => set((x) => { x.client.anonymous = v; })} disabled={ro} error={errors["client.anonymous"]} />

      <Sub>Console</Sub>
      <Switch label="console.error" checked={c.console_error} onChange={(v) => set((x) => { x.client.console_error = v; })} disabled={ro} error={errors["client.console_error"]} />
      <Switch label="console.warn" hint="Noisy: off by default." checked={c.console_warn} onChange={(v) => set((x) => { x.client.console_warn = v; })} disabled={ro} error={errors["client.console_warn"]} />

      <Sub>API calls</Sub>
      <Switch label="Server errors (5xx)" checked={c.api_5xx} onChange={(v) => set((x) => { x.client.api_5xx = v; })} disabled={ro} error={errors["client.api_5xx"]} />
      <Switch label="Client errors (4xx)" checked={c.api_4xx} onChange={(v) => set((x) => { x.client.api_4xx = v; })} disabled={ro} error={errors["client.api_4xx"]} />
      <Row label="Ignored 4xx statuses" hint="Expected answers that are not worth an issue, such as 401 and 404." error={errors["client.api_4xx_ignore"]}>
        <ChipEditor label="ignored statuses" items={c.api_4xx_ignore.map(String)} disabled={ro || !c.api_4xx} placeholder="Status, e.g. 422" check={checkStatus}
          onChange={(next) => set((x) => { x.client.api_4xx_ignore = next.map(Number).sort((a, b) => a - b); })} />
      </Row>
      <Switch label="Network failures" hint="Requests that never got an answer." checked={c.network} onChange={(v) => set((x) => { x.client.network = v; })} disabled={ro} error={errors["client.network"]} />
      <Switch label="Slow API calls" checked={c.slow_api} onChange={(v) => set((x) => { x.client.slow_api = v; })} disabled={ro} error={errors["client.slow_api"]} />
      <NumberField path="client.slow_api_ms" label="Slow call threshold" hint="A call slower than this is recorded as slow." value={c.slow_api_ms} onChange={(v) => set((x) => { x.client.slow_api_ms = v; })} disabled={ro || !c.slow_api} error={errors["client.slow_api_ms"]} />

      <Sub>Page behaviour</Sub>
      <Switch label="Content security policy violations" checked={c.csp} onChange={(v) => set((x) => { x.client.csp = v; })} disabled={ro} error={errors["client.csp"]} />
      <Switch label="Long tasks" hint="Moments the page froze." checked={c.longtask} onChange={(v) => set((x) => { x.client.longtask = v; })} disabled={ro} error={errors["client.longtask"]} />
      <NumberField path="client.longtask_ms" label="Long task threshold" value={c.longtask_ms} onChange={(v) => set((x) => { x.client.longtask_ms = v; })} disabled={ro || !c.longtask} error={errors["client.longtask_ms"]} />
      <Switch label="WebGL failures" hint="Maps and 3D charts that could not start." checked={c.webgl} onChange={(v) => set((x) => { x.client.webgl = v; })} disabled={ro} error={errors["client.webgl"]} />
      <Switch label="Page views" hint="Which screen was open, never its contents." checked={c.pageviews} onChange={(v) => set((x) => { x.client.pageviews = v; })} disabled={ro} error={errors["client.pageviews"]} />
      <Switch label="Breadcrumbs" hint="The last 50 steps before an error: navigation, clicks, API calls." checked={c.breadcrumbs} onChange={(v) => set((x) => { x.client.breadcrumbs = v; })} disabled={ro} error={errors["client.breadcrumbs"]} />
    </Section>
  );
}

export function PrivacySection({ d, set, errors, ro }: SectionProps) {
  return (
    <Section title="Privacy" note="What people can control and which URL parts are kept.">
      <Switch label="Let people opt out" hint="Adds a switch in each person's account preferences that stops capture for them." checked={d.privacy.allow_user_opt_out} onChange={(v) => set((x) => { x.privacy.allow_user_opt_out = v; })} disabled={ro} error={errors["privacy.allow_user_opt_out"]} />
      <Row label="Query keys kept" hint="Only these URL query keys are recorded; other keys are dropped." error={errors["privacy.query_keys_allowed"]}>
        <ChipEditor label="query keys" items={d.privacy.query_keys_allowed} disabled={ro} placeholder="Key, e.g. tab"
          check={(v) => (QUERY_KEY.test(v) ? null : "Use letters, digits, dot, dash or underscore, up to 40.")} onChange={(next) => set((x) => { x.privacy.query_keys_allowed = next; })} />
      </Row>
    </Section>
  );
}
