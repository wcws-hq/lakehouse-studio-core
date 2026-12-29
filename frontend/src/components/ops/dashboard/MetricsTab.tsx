// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, Eye, FileText, Radio } from "lucide-react";
import { useMemo, useState } from "react";
import { API } from "@/app/lib";
import { Button, EmptyState, SearchInput, Skeleton, copyText } from "@/components/shell";
import { Card, CopyButton, Muted } from "./ui";

const PATH = "/api/metrics";
const ALL_QUERY = "?environment=all";
const PREVIEW_LINES = 400;

function scrapeConfig(all: boolean): string {
  const url = new URL(API);
  return [
    "scrape_configs:",
    "  - job_name: lakehouse-studio",
    `    metrics_path: ${PATH}`,
    ...(all ? ["    params:", "      environment: [all]"] : []),
    `    scheme: ${url.protocol.replace(":", "")}`,
    "    static_configs:",
    `      - targets: ["${url.host}"]`,
    "    authorization:",
    "      type: Bearer",
    "      credentials: <API_TOKEN>",
    "",
  ].join("\n");
}

const SAMPLE = /^([a-zA-Z_:][\w:]*)(\{.*\})?\s+(\S+)(.*)$/;

/** One line of the Prometheus text format: comments muted, samples split into name, labels and value. */
function MetricLine({ line }: { line: string }) {
  if (line.startsWith("#")) return <div className="text-[var(--faint)]">{line}</div>;
  const m = SAMPLE.exec(line);
  if (!m) return <div>{line}</div>;
  return (
    <div>
      <span className="text-[var(--accent-text)]">{m[1]}</span>
      {m[2] && <span className="text-[var(--muted)]">{m[2]}</span>}
      <span className="font-semibold text-[var(--accent-4)]"> {m[3]}</span>
      {m[4] && <span className="text-[var(--muted)]">{m[4]}</span>}
    </div>
  );
}

function Endpoint({ label, url }: { label: string; url: string }) {
  return (
    <div>
      <div className="mb-1 text-[12px] text-[var(--muted)]">{label}</div>
      <div className="flex items-center gap-2 rounded-md border border-[var(--line)] bg-[var(--bg)] py-1 pl-3 pr-1.5">
        <code className="min-w-0 flex-1 break-all font-mono text-[12px]">{url}</code>
        <CopyButton text={url} what="Metrics address" label={`Copy ${label.toLowerCase()} address`} />
      </div>
    </div>
  );
}

type Preview = { all: boolean; lines: string[] } | { all: boolean; error: string };

export function MetricsTab({ managed }: { managed: boolean }) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState<"one" | "all" | null>(null);
  const [filter, setFilter] = useState("");

  const load = async (all: boolean) => {
    setBusy(all ? "all" : "one");
    try {
      const res = await fetch(`${API}/api/metrics${all ? ALL_QUERY : ""}`);
      if (res.status === 403) setPreview({ all, error: "You need the metrics.read permission to read the metrics." });
      else if (!res.ok) setPreview({ all, error: `The metrics endpoint answered ${res.status}.` });
      else setPreview({ all, lines: (await res.text()).split("\n").filter((l) => l !== "") });
    } catch {
      setPreview({ all, error: "Could not reach the Lakehouse Studio API. Check that it is running." });
    } finally {
      setBusy(null);
    }
  };

  const lines = preview && "lines" in preview ? preview.lines : null;
  const matching = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return q ? (lines ?? []).filter((l) => l.toLowerCase().includes(q)) : lines ?? [];
  }, [lines, filter]);
  const shown = matching.slice(0, PREVIEW_LINES);
  const matches = matching.length;

  const endpoint = (all: boolean) => `${API}${PATH}${all ? ALL_QUERY : ""}`;
  return (
    <div className="flex flex-col gap-3">
      <Card title="Prometheus endpoint" icon={<Radio />} hue="amber" note="Point Prometheus, Grafana Agent or any OpenMetrics scraper at this address. It needs an API token of a user or service principal that holds the metrics.read permission.">
        <div className={managed ? "grid gap-3 lg:grid-cols-2" : undefined}>
          <Endpoint label="This workspace" url={endpoint(false)} />
          {managed && <Endpoint label="All environments" url={endpoint(true)} />}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button icon={<Copy />} onClick={() => void copyText(scrapeConfig(false), "Scrape config")}>Copy scrape config</Button>
          {managed && <Button icon={<Copy />} onClick={() => void copyText(scrapeConfig(true), "Scrape config")}>Copy scrape config for all environments</Button>}
        </div>
        <p className="mt-3 text-[12px] text-[var(--muted)]">
          The copied snippet is a prometheus.yml job with metrics_path {PATH}. Replace &lt;API_TOKEN&gt; with your token.
          {managed && " The all-environments document merges every running workspace and adds an environment label to each sample."}
        </p>
      </Card>

      <Card title="Preview" icon={<FileText />} hue="cyan" note="Reads the live document with your own sign-in, so you can check what a scraper will see."
        action={(
          <span className="flex items-center gap-2">
            <Button size="sm" icon={<Eye />} loading={busy === "one"} disabled={busy !== null} onClick={() => void load(false)}>Show metrics</Button>
            {managed && <Button size="sm" icon={<Eye />} loading={busy === "all"} disabled={busy !== null} onClick={() => void load(true)}>Show all environments</Button>}
          </span>
        )}>
        {busy !== null && !preview && (
          <div className="flex flex-col gap-2 rounded-md border border-[var(--line)] bg-[var(--bg)] p-3" role="status" aria-label="Loading metrics">
            {[72, 48, 86, 60, 38, 78].map((w, i) => <Skeleton key={i} className="h-3" style={{ width: `${w}%` }} />)}
          </div>
        )}
        {!preview && busy === null && <EmptyState compact art="chart" title="Nothing loaded yet" description="Choose Show metrics to read the Prometheus document." />}
        {preview && "error" in preview && <p role="alert" className="rounded-md border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[13px] text-[var(--err)]">{preview.error}</p>}
        {lines && (
          <>
            <div className="mb-2 flex flex-wrap items-center gap-3">
              <SearchInput value={filter} onValueChange={setFilter} placeholder="Search lines" aria-label="Search metric lines" />
              <span className="text-[12px] text-[var(--muted)]" aria-live="polite">
                {filter.trim() ? `${matches.toLocaleString()} of ${lines.length.toLocaleString()} lines match` : `${lines.length.toLocaleString()} lines`}
                {matches > PREVIEW_LINES ? `, showing the first ${PREVIEW_LINES}` : ""}
                {preview?.all ? ", all environments" : ""}
              </span>
            </div>
            {shown.length === 0 ? <Muted>No line matches.</Muted> : (
              <pre tabIndex={0} aria-label="Prometheus metrics" className="max-h-[420px] overflow-auto rounded-md border border-[var(--line)] bg-[var(--bg)] p-3 font-mono text-[12px] leading-5">
                {shown.map((l, i) => <MetricLine key={i} line={l} />)}
              </pre>
            )}
          </>
        )}
      </Card>
    </div>
  );
}
