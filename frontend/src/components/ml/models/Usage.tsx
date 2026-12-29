// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { scriptApi } from "@/components/env/envStore";
import { Tabs } from "@/components/shell";
import { CodeBlock, useCanRunModels } from "../ui";
import { CopyButton, endpointHref, serveHref, type VersionDetailData } from "./shared";

function pyDict(x: unknown): string {
  return JSON.stringify(x, null, 2).replace(/\bnull\b/g, "None").replace(/\btrue\b/g, "True").replace(/\bfalse\b/g, "False");
}

function Snippet({ text, label, what }: { text: string; label: string; what: string }) {
  return (
    <div className="relative">
      <div className="absolute right-2 top-2 z-10"><CopyButton text={text} label={label} what={what} /></div>
      <CodeBlock maxHeight={320}>{text}</CodeBlock>
    </div>
  );
}

/** Real ways to use a version: load it with MLflow by version or alias, or call a serving endpoint that runs it. */
export function UsageSnippets({ data }: { data: VersionDetailData }) {
  const [mode, setMode] = useState<"python" | "curl">("python");
  const canRun = useCanRunModels();
  const refs = [`models:/${data.name}/${data.version}`, ...data.aliases.map((a) => `models:/${data.name}@${a}`)];
  const python = [
    "import os", "import mlflow", "", 'os.environ["MLFLOW_TRACKING_TOKEN"] = "<your access token>"  # Settings > Developer > Access tokens', `mlflow.set_registry_uri("${scriptApi()}")`, `mlflow.set_tracking_uri("${scriptApi()}")`, "",
    ...refs.flatMap((r, i) => [`${i === 0 ? "# By version" : `# By alias @${data.aliases[i - 1]}`}`, `model = mlflow.pyfunc.load_model("${r}")`, ""]),
    ...(data.input_example != null ? ["# Predict with the logged input example", `import pandas as pd`, `df = pd.DataFrame(${pyDict(data.input_example)})`, "predictions = model.predict(df)"] : ["predictions = model.predict(data)"]),
  ].join("\n");
  const ex = data.input_example as { columns?: string[]; data?: unknown[][] } | null;
  const body = ex && Array.isArray(ex.columns) && Array.isArray(ex.data) ? { dataframe_split: ex } : { inputs: "<model input>" };
  const ep = data.downstream.find((d) => d.desired_state === "running") ?? data.downstream[0];
  const curl = ep
    ? ["curl \\", "  -X POST \\", '  -H "Content-Type: application/json" \\', `  -d '${JSON.stringify(body).replace(/'/g, "'\\''")}' \\`, `  ${scriptApi()}/api/serving/${encodeURIComponent(ep.name)}/invocations`].join("\n")
    : null;

  return (
    <div>
      <Tabs value={mode} onChange={setMode} tabs={[{ value: "python", label: "Python (MLflow)" }, { value: "curl", label: "Serving endpoint (curl)" }]} className="mb-3" />
      {mode === "python" && <Snippet text={python} label="Copy Python snippet" what="Code" />}
      {mode === "curl" && (curl
        ? <><p className="mb-2 text-[var(--muted)]">Query <Link href={endpointHref(ep.name)} className="text-[var(--link)] hover:underline">{ep.name}</Link>, which serves this version{ep.desired_state === "running" ? "" : " (currently stopped)"}.</p><Snippet text={curl} label="Copy curl command" what="Command" /></>
        : <p className="text-[var(--muted)]">No serving endpoint runs this version yet. {canRun
          ? <><Link href={serveHref(data.name, { version: data.version })} className="text-[var(--link)] hover:underline">Serve this version</Link> to get a query URL.</>
          : <>Serving it starts the model&apos;s code on the server, which needs the code.execute permission. A workspace administrator can grant it.</>}</p>)}
    </div>
  );
}
