// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { Code } from "lucide-react";
import { Badge, Button, Dialog, Tabs } from "@/components/shell";
import { CodeSnippet, CopyField } from "../../gateway/ui";
import { invokeSnippets } from "./config";
import type { Agent } from "./types";

type Lang = "curl" | "python";

function SnippetsDialog({ agent, endpoint, onClose }: { agent: Agent; endpoint: string; onClose: () => void }) {
  const [lang, setLang] = useState<Lang>("curl");
  const snippets = invokeSnippets(agent.name, endpoint);
  return (
    <Dialog title="Call the deployed agent" width={680} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}
      description={`Runs version ${agent.deployed_version ?? agent.version}. Pass conversation_id from a response to continue a conversation when memory is on.`}>
      <div className="flex flex-col gap-3">
        <CopyField text={`POST ${endpoint}`} label="Copy endpoint" what="Endpoint" />
        <Tabs<Lang> value={lang} onChange={setLang} tabs={[{ value: "curl", label: "curl" }, { value: "python", label: "Python" }]} />
        <CodeSnippet text={snippets[lang]} label="Copy snippet" what="Snippet" />
        <p className="text-[12px] text-[var(--muted)]">
          Replace <span className="mono">&lt;YOUR_TOKEN&gt;</span> with an access token from <Link href="/settings/user/developer/access-tokens" className="text-[var(--link)] hover:underline">Settings, Developer, Access tokens</Link>.
          The caller needs the Can run permission on this agent.
        </p>
      </div>
    </Dialog>
  );
}

/** Shows whether the agent is deployed, which version serves, and the endpoint with ready-to-copy snippets. */
export default function EndpointInfo({ agent }: { agent: Agent }) {
  const [open, setOpen] = useState(false);
  if (!agent.deployed || !agent.endpoint) {
    return <div className="mb-4 flex flex-wrap items-center gap-2 text-[var(--muted)]"><Badge>Not deployed</Badge><span>Deploy a saved version to serve it at <span className="mono">/api/agents/{agent.name}/invoke</span>.</span></div>;
  }
  return (
    <div className="mb-4 flex flex-wrap items-center gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2">
      <Badge tone="ok" dot>Deployed v{agent.deployed_version}</Badge>
      {agent.deployed_version !== null && agent.deployed_version < agent.version && <Badge tone="warn">Latest is v{agent.version}</Badge>}
      <span className="mono min-w-0 truncate text-[12px]">POST {agent.endpoint}</span>
      <Button size="sm" icon={<Code />} onClick={() => setOpen(true)}>Get code</Button>
      {open && <SnippetsDialog agent={agent} endpoint={agent.endpoint} onClose={() => setOpen(false)} />}
    </div>
  );
}
