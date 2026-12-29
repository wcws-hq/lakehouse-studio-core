// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { Copy, ExternalLink } from "lucide-react";
import { IconButton, copyText } from "@/components/shell";

const RELEASE = "v1.1.0";
const ZIP = "delta-sharing-server-1.1.0.zip";

const DOWNLOAD = `curl -LO https://github.com/delta-io/delta-sharing/releases/download/${RELEASE}/${ZIP}
unzip ${ZIP}
cd delta-sharing-server-1.1.0`;

const CONFIG = `version: 1
shares:
- name: "demo_share"
  schemas:
  - name: "demo_schema"
    tables:
    - name: "items"
      location: "s3a://YOUR-BUCKET/path/to/delta-table"
      id: "00000000-0000-0000-0000-000000000000"
host: "localhost"
port: 8080
endpoint: "/delta-sharing"
authorization:
  bearerToken: "my-secret-token"`;

const START = `export AWS_ACCESS_KEY_ID=...
export AWS_SECRET_ACCESS_KEY=...
bin/delta-sharing-server -- --config server.yaml`;

const PROFILE = `{
  "shareCredentialsVersion": 1,
  "endpoint": "http://localhost:8080/delta-sharing",
  "bearerToken": "my-secret-token"
}`;

function Code({ children, label }: { children: string; label: string }) {
  return (
    <div className="group relative">
      <pre className="overflow-x-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 pr-11 font-mono text-[12px] leading-relaxed">{children}</pre>
      <IconButton size="sm" label={`Copy ${label}`} icon={<Copy />} onClick={() => { void copyText(children, label); }} className="absolute right-2 top-2 opacity-60 group-hover:opacity-100" />
    </div>
  );
}

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <li className="flex gap-3">
      <span className="ls-primary mt-0.5 grid size-6 shrink-0 place-items-center rounded-full text-[12px] font-semibold">{n}</span>
      <div className="min-w-0 flex-1 space-y-2">
        <div className="font-semibold">{title}</div>
        {children}
      </div>
    </li>
  );
}

/** How to publish a Delta table with the open-source Delta Sharing reference server and connect it here. */
export default function ReferenceServerHelp() {
  return (
    <div className="space-y-4">
      <p className="text-[var(--muted)]">
        The Delta Sharing project ships an open-source reference server. Run it yourself to publish a Delta table and add it here as a provider.
        You need Java 11 or newer. The server reads tables from cloud storage (S3, Azure or Google Cloud Storage); it cannot serve a
        local folder, so point it at a bucket you own.
      </p>
      <ol className="space-y-5">
        <Step n={1} title="Download the server">
          <p className="text-[var(--muted)]">
            {RELEASE} is the newest release on GitHub that attaches the server zip. Newer releases only publish the Python and Spark connectors.
          </p>
          <Code label="download commands">{DOWNLOAD}</Code>
        </Step>
        <Step n={2} title="Write server.yaml">
          <p className="text-[var(--muted)]">One share, one schema, one table. Every table needs a unique id. Use s3a:// for S3, abfss:// for Azure Data Lake or gs:// for Google Cloud Storage.</p>
          <Code label="server.yaml">{CONFIG}</Code>
        </Step>
        <Step n={3} title="Start the server">
          <p className="text-[var(--muted)]">Cloud credentials come from the standard environment variables of the storage provider (AWS shown).</p>
          <Code label="start commands">{START}</Code>
          <p className="text-[var(--muted)]">It listens on http://localhost:8080/delta-sharing.</p>
        </Step>
        <Step n={4} title="Connect it as a provider">
          <p className="text-[var(--muted)]">
            Choose Connect a provider and paste this profile. A wrong token is rejected with an HTTP 401 message. Lakehouse Studio only connects to public
            addresses by default: to use a server on this machine or your network, the server administrator lists its host in the
            LAKEHOUSE_FETCH_ALLOW_HOSTS environment variable (for example localhost) and restarts the backend.
          </p>
          <Code label="profile">{PROFILE}</Code>
        </Step>
      </ol>
      <p className="text-[var(--muted)]">
        Full configuration options are in the{" "}
        <a href="https://github.com/delta-io/delta-sharing#delta-sharing-reference-server" target="_blank" rel="noreferrer"
          className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">
          Delta Sharing README<ExternalLink size={12} />
        </a>.
      </p>
    </div>
  );
}
