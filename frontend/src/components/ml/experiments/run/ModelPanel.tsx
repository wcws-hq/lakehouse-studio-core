// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { Box, Copy } from "lucide-react";
import { scriptApi } from "@/components/env/envStore";
import { Button, IconButton, IconTile, Tabs, copyText } from "@/components/shell";
import { CodeBlock, KeyValues, fmtTime, linkCls } from "@/components/ml/ui";
import { enc, trackingSetup } from "../types";
import type { LoggedModel, SchemaColumn } from "./types";

type Flavor = "pandas" | "spark" | "rest";

const SPARK_RESULT: Record<string, string> = { double: "double", float: "float", long: "long", integer: "int", boolean: "boolean", string: "string" };
const TH = "sticky top-0 border-b border-[var(--line)] bg-[var(--raised)] px-3 py-2 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";
const TD = "border-b border-[var(--divider)] px-3 py-2";

function CopyBlock({ code }: { code: string }) {
  return (
    <div className="relative">
      <IconButton size="sm" label="Copy code" icon={<Copy />} className="absolute right-2 top-2 z-10" onClick={() => { void copyText(code, "Code"); }} />
      <CodeBlock maxHeight={340} className="pr-12">{code}</CodeBlock>
    </div>
  );
}

/** Tensor columns carry dtype and shape in `tensor-spec`; plain columns carry just a type name. */
function describeType(c: SchemaColumn): string {
  const spec = c["tensor-spec"];
  if (spec && typeof spec === "object" && "dtype" in spec) return `tensor (${String(spec.dtype)}, shape ${JSON.stringify("shape" in spec ? spec.shape : [])})`;
  return c.type;
}

function sparkType(c: SchemaColumn | undefined): string {
  const spec = c?.["tensor-spec"];
  const name = spec && typeof spec === "object" && "dtype" in spec ? String(spec.dtype) : c?.type ?? "double";
  return name.startsWith("float") ? "double" : name.startsWith("int") ? "long" : name;
}

function inputColumns(model: LoggedModel): SchemaColumn[] {
  return (model.signature?.inputs ?? []).filter((c) => c.name);
}

/** The data part of the example, in the shape the REST endpoint expects. */
function restPayload(model: LoggedModel): unknown {
  const ex = model.input_example;
  if (ex && typeof ex === "object" && ("dataframe_split" in ex || "dataframe_records" in ex || "inputs" in ex || "instances" in ex)) return ex;
  if (ex && typeof ex === "object" && "columns" in ex && "data" in ex) return { dataframe_split: ex };
  const cols = inputColumns(model);
  return { dataframe_split: { columns: cols.map((c) => c.name), data: [cols.map(() => "<value>")] } };
}

function pandasData(model: LoggedModel): string {
  const p = restPayload(model);
  if (p && typeof p === "object") {
    if ("dataframe_split" in p) return `pd.DataFrame(**${JSON.stringify(p.dataframe_split, null, 2).replace(/\n/g, "\n    ")})`;
    if ("dataframe_records" in p) return `pd.DataFrame(${JSON.stringify(p.dataframe_records, null, 2).replace(/\n/g, "\n    ")})`;
  }
  return JSON.stringify(p, null, 2);
}

function modelUri(runId: string, model: LoggedModel): string {
  return `runs:/${runId}/${model.name ?? "model"}`;
}

function snippets(runId: string, model: LoggedModel): Record<Flavor, string> {
  const uri = modelUri(runId, model);
  const out = sparkType(model.signature?.outputs?.[0]);
  const endpoint = model.endpoints[0]?.name;
  return {
    pandas: `${trackingSetup()}
import pandas as pd

logged_model = "${uri}"

# Load the model as a generic Python function
loaded_model = mlflow.pyfunc.load_model(logged_model)

# Predict on a pandas DataFrame
data = ${pandasData(model)}
print(loaded_model.predict(data))`,
    spark: `${trackingSetup()}
from pyspark.sql import SparkSession

spark = SparkSession.builder.getOrCreate()

logged_model = "${uri}"

# Load the model as a Spark UDF
predict = mlflow.pyfunc.spark_udf(spark, model_uri=logged_model, result_type="${SPARK_RESULT[out] ?? "double"}")

df = spark.read.table("<table>")  # needs the model's input columns
df.withColumn("prediction", predict(*df.columns)).show()`,
    rest: `# 1. Register this model (Register model button above).
# 2. Create a serving endpoint for the registered version under Serving.
# 3. Call the endpoint:
curl -X POST "${scriptApi()}/api/serving/${endpoint ?? "<endpoint-name>"}/invocations" \\
  -H "Content-Type: application/json" \\
  -d '${JSON.stringify(restPayload(model))}'`,
  };
}

function SchemaTable({ title, cols }: { title: string; cols: SchemaColumn[] }) {
  return (
    <div className="min-w-0 flex-1">
      <div className="mb-2 font-semibold">{title}</div>
      <div className="max-h-72 overflow-auto rounded-lg border border-[var(--line)]">
        <table className="w-full border-separate border-spacing-0 text-[13px]">
          <thead><tr><th className={TH}>Name</th><th className={TH}>Type</th></tr></thead>
          <tbody>{cols.map((c, i) => <tr key={`${c.name}-${i}`} className="hover:bg-[var(--hover)]"><td className={TD}>{c.name ?? "(unnamed)"}</td><td className={TD}>{describeType(c)}{c.required === false ? " (optional)" : ""}</td></tr>)}</tbody>
        </table>
      </div>
    </div>
  );
}

/** What the artifact tree shows when a logged model folder is selected: where it is, how it was registered and how to use it. */
export function ModelPanel({ runId, model, onRegister, canRegister }: { runId: string; model: LoggedModel; onRegister: () => void; canRegister: boolean }) {
  const [flavor, setFlavor] = useState<Flavor>("pandas");
  const code = snippets(runId, model);
  const inputs = model.signature?.inputs ?? [];
  const outputs = model.signature?.outputs ?? [];
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3"><IconTile icon={<Box />} hue="violet" size="md" /><div className="min-w-0"><div className="truncate text-[15px] font-semibold">{model.name ?? model.model_id}</div><div className="mono truncate text-xs text-[var(--muted)]">{model.model_id}</div></div></div>
        {canRegister && <Button variant="primary" onClick={onRegister}>Register model</Button>}
      </div>

      <KeyValues rows={[
        ["Full path", <span key="p" className="mono break-all text-xs">{modelUri(runId, model)}</span>],
        ["Model URI", <span key="u" className="mono break-all text-xs">models:/{model.model_id}</span>],
        ["Flavors", model.flavors.length ? model.flavors.join(", ") : "-"],
        ["MLflow version", model.mlflow_version ?? "-"],
        ["Python version", model.python_version ?? "-"],
        ["Logged at", fmtTime(model.creation_time)],
        ["Registered versions", model.registered.length === 0 ? <span key="r" className="text-[var(--muted)]">Not registered yet</span>
          : <div key="r" className="flex flex-wrap gap-x-4 gap-y-1">{model.registered.map((v) => <Link key={`${v.name}-${v.version}`} className={linkCls} href={`/models/${enc(v.name)}/versions/${v.version}`}>{v.name} v{v.version}</Link>)}</div>],
        ["Serving endpoints", model.endpoints.length === 0 ? <span key="e" className="text-[var(--muted)]">None</span>
          : <div key="e" className="flex flex-wrap gap-x-4 gap-y-1">{model.endpoints.map((e) => <Link key={e.name} className={linkCls} href={`/serving/${enc(e.name)}`}>{e.name}</Link>)}</div>],
      ]} />

      <section>
        <div className="mb-2 font-semibold">Model schema</div>
        {inputs.length === 0 && outputs.length === 0 ? <div className="text-[var(--muted)]">This model was logged without a signature. Pass <span className="mono">signature=infer_signature(X, y)</span> to <span className="mono">log_model</span> to record input and output types.</div> : (
          <div className="flex flex-wrap gap-4"><SchemaTable title="Inputs" cols={inputs} />{outputs.length > 0 && <SchemaTable title="Outputs" cols={outputs} />}</div>
        )}
      </section>

      <section>
        <div className="mb-2 font-semibold">Make predictions</div>
        <Tabs<Flavor> tabs={[{ value: "pandas", label: "Python (pandas)" }, { value: "spark", label: "Spark UDF" }, { value: "rest", label: "REST (curl)" }]} value={flavor} onChange={setFlavor} className="mb-3" />
        <CopyBlock code={code[flavor]} />
      </section>
    </div>
  );
}
