// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { Bot, ChevronDown, History, Rocket, Save, ShieldCheck, Square } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, Menu, Page, PageHeader, Skeleton, Tabs, Tooltip, toast } from "@/components/shell";
import { Banner, ErrorBox, useFetch } from "@/components/ml/ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { fmtAgo } from "../../gateway/ui";
import AgentEditor from "./AgentEditor";
import ConversationsTab from "./ConversationsTab";
import EndpointInfo from "./EndpointInfo";
import RunDrawer from "./RunDrawer";
import RunPanel from "./RunPanel";
import RunsTab from "./RunsTab";
import SetupBanner from "./SetupBanner";
import { AGENTS_TAB_HREF, agentConfig, agentHref, agentPath, canon, emptyConfig, lacksToolSupport, parseSchema, schemaText, withoutName } from "./config";
import { useAgentChat } from "./useAgentChat";
import type { Agent, AgentConfig, AgentVersion, AgentsStatus, Catalog } from "./types";

type PageTab = "configure" | "runs" | "conversations";

/** The agent page: configuration editor and run panel side by side, plus run history and conversations. `name` is null on the create page. */
export default function AgentPage({ name }: { name: string | null }) {
  const router = useRouter();
  const isNew = name === null;
  const status = useFetch<AgentsStatus>("/api/agents/status");
  const catalog = useFetch<Catalog>("/api/agents/catalog");
  const versions = useFetch<{ items: AgentVersion[] }>(name ? `${agentPath(name)}/versions` : null);

  const [agent, setAgent] = useState<Agent | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [edited, setDraft] = useState<AgentConfig | null>(null);
  // The create page starts from a blank config as soon as the catalog tells us the default engine; edits replace it.
  const blank = useMemo(() => (isNew && catalog.data ? emptyConfig(catalog.data.sql.default_engine) : null), [isNew, catalog.data]);
  const draft = edited ?? blank;
  const [schema, setSchema] = useState("");
  const [base, setBase] = useState<string | null>(null);
  const [loadedVersion, setLoadedVersion] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [deploying, setDeploying] = useState(false);
  const [tab, setTab] = useState<PageTab>("configure");
  const [openRun, setOpenRun] = useState<string | null>(null);
  const [permissions, setPermissions] = useState(false);

  const adopt = useCallback((a: Agent) => {
    const c = agentConfig(a);
    setAgent(a);
    setDraft(c);
    setSchema(schemaText(c));
    setBase(canon(c));
    setLoadedVersion(null);
  }, []);

  useEffect(() => {
    if (!name) return;
    let alive = true;
    api<Agent>(agentPath(name)).then((a) => { if (alive) adopt(a); }).catch((e: Error) => { if (alive) setLoadError(e.message); });
    return () => { alive = false; };
  }, [name, adopt]);

  const parsed = useMemo(() => (draft?.output.type === "json" ? parseSchema(schema) : { schema: null }), [draft?.output.type, schema]);
  const schemaError = "error" in parsed ? parsed.error : null;
  const effective = useMemo<AgentConfig | null>(
    () => (draft && !("error" in parsed) ? { ...draft, output: { type: draft.output.type, schema: parsed.schema } } : null),
    [draft, parsed],
  );
  const dirty = isNew || (effective ? canon(effective) !== base : true);

  const getRunConfig = useCallback(() => (effective ? withoutName(effective) : null), [effective]);
  const chat = useAgentChat(name, getRunConfig);

  const models = catalog.data?.models ?? status.data?.models ?? [];
  const blocked = isNew ? "Save the agent first, then you can run it and try unsaved edits before saving a new version."
    : status.data && !status.data.chat_ready ? "No chat model is enabled in the AI Gateway."
    : schemaError ? "Fix the JSON schema to run the agent."
    : null;
  const toolsWarning = draft ? lacksToolSupport(draft.model, draft.tools, models) : false;

  async function save() {
    if (!effective) return;
    if (isNew && !effective.name.trim()) { toast.error("Enter a name for the agent"); return; }
    setSaving(true);
    try {
      if (name === null) {
        const a = await api<Agent>("/api/agents", { method: "POST", body: JSON.stringify({ ...effective, name: effective.name.trim() }) });
        toast.success(`Created ${a.name}`);
        router.replace(agentHref(a.name));
      } else {
        const a = await api<Agent>(agentPath(name), { method: "PUT", body: JSON.stringify(withoutName(effective)) });
        adopt(a);
        toast.success(`Saved version ${a.version}`);
        versions.reload();
      }
    } catch (e) { toast.error(e); } finally { setSaving(false); }
  }

  async function deploy(version?: number) {
    if (!name) return;
    setDeploying(true);
    try {
      const a = await api<Agent>(`${agentPath(name)}/deploy`, { method: "POST", body: JSON.stringify(version ? { version } : {}) });
      setAgent(a);
      toast.success(`Deployed version ${version ?? a.version}`);
    } catch (e) { toast.error(e); } finally { setDeploying(false); }
  }

  async function undeploy() {
    if (!name) return;
    setDeploying(true);
    try { setAgent(await api<Agent>(`${agentPath(name)}/undeploy`, { method: "POST" })); toast.success("Agent undeployed"); } catch (e) { toast.error(e); } finally { setDeploying(false); }
  }

  async function loadVersion(v: number) {
    if (!name) return;
    try {
      const a = await api<Agent>(`${agentPath(name)}?version=${v}`);
      const c = agentConfig(a);
      setDraft({ ...c, name });
      setSchema(schemaText(c));
      setLoadedVersion(v);
    } catch (e) { toast.error(e); }
  }

  const versionItems = (versions.data?.items ?? []).map((v) => ({
    label: `Version ${v.version}${agent?.deployed_version === v.version ? " (deployed)" : agent?.version === v.version ? " (latest)" : ""}`,
    description: `${v.summary || "No summary"} · ${fmtAgo(v.created_at)}${v.updated_by ? ` by ${v.updated_by}` : ""}`,
    items: [
      { label: "Load into the editor", onSelect: () => { void loadVersion(v.version); } },
      { label: "Deploy this version", onSelect: () => { void deploy(v.version); }, disabled: agent?.deployed_version === v.version },
    ],
  }));

  const behind = !!agent?.deployed && agent.deployed_version !== null && agent.deployed_version < agent.version;
  const title = (
    <span className="flex items-center gap-2">
      <span className="truncate">{isNew ? "New agent" : name}</span>
      {agent && <Badge>v{agent.version}</Badge>}
      {!isNew && dirty && <Badge tone="warn">Unsaved changes</Badge>}
    </span>
  );

  const actions = (
    <>
      {!isNew && (
        <>
          <Menu align="end" width={360} trigger={<Button icon={<History />} iconRight={<ChevronDown />}>Versions</Button>}
            items={versionItems.length ? versionItems : [{ label: versions.error ?? "No versions yet", disabled: true }]} />
          <IconButton label="Permissions" icon={<ShieldCheck />} className="border border-[var(--control-border)]" onClick={() => setPermissions(true)} />
          {agent?.deployed ? (
            <>
              {behind && (
                <Tooltip label={dirty ? "Save your changes first" : `Serve version ${agent.version}`}>
                  <span><Button icon={<Rocket />} loading={deploying} disabled={dirty} onClick={() => { void deploy(); }}>Deploy latest</Button></span>
                </Tooltip>
              )}
              <Button icon={<Square />} loading={deploying} onClick={() => { void undeploy(); }}>Undeploy</Button>
            </>
          ) : (
            <Tooltip label={dirty ? "Save your changes first, then deploy the saved version" : "Serve the latest saved version at the invoke endpoint"}>
              <span><Button icon={<Rocket />} loading={deploying} disabled={dirty || !agent} onClick={() => { void deploy(); }}>Deploy</Button></span>
            </Tooltip>
          )}
        </>
      )}
      <Button variant="primary" icon={<Save />} loading={saving} disabled={!effective || (!isNew && !dirty)} onClick={() => { void save(); }}>{isNew ? "Create agent" : "Save new version"}</Button>
    </>
  );

  return (
    <Page>
      <PageHeader
        breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Agents", href: AGENTS_TAB_HREF }, { label: isNew ? "New agent" : name }]}
        icon={<Bot />} iconHue="violet"
        title={title}
        description={agent?.description || (isNew ? "Give a model instructions and tools, then run it and deploy it as an endpoint." : undefined)}
        actions={actions}
        tabs={!isNew ? (
          <Tabs<PageTab> value={tab} onChange={setTab} tabs={[
            { value: "configure", label: "Configure and run" },
            { value: "runs", label: "Runs", count: agent?.run_count },
            { value: "conversations", label: "Conversations" },
          ]} />
        ) : undefined}
      />
      {status.data && !status.data.chat_ready && <SetupBanner status={status.data} />}
      {status.error && <div className="mb-4"><ErrorBox>{status.error}</ErrorBox></div>}
      {loadError && <ErrorBox>{loadError}</ErrorBox>}
      {agent && <EndpointInfo agent={agent} />}
      {loadedVersion !== null && <Banner>Version {loadedVersion} is loaded in the editor. Save to publish it as a new version.</Banner>}
      {toolsWarning && tab === "configure" && <Banner tone="warn">The chosen model does not support tools, so runs will fail to call the tools this agent has.</Banner>}

      {tab === "configure" && !loadError && (
        catalog.error ? <ErrorBox>{catalog.error}</ErrorBox>
        : !draft || !catalog.data ? (
          <div className="grid items-start gap-4 lg:grid-cols-2" aria-busy><Skeleton className="h-[520px] rounded-xl" /><Skeleton className="h-[520px] rounded-xl" /></div>
        ) : (
          <div className="grid items-start gap-4 lg:grid-cols-2">
            <div className="min-w-0 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
              <AgentEditor draft={draft} isNew={isNew} catalog={catalog.data} schemaText={schema} schemaError={schemaError}
                onChange={(patch) => setDraft({ ...draft, ...patch })} onSchemaText={setSchema} />
            </div>
            <div className="min-w-0 lg:sticky lg:top-4 lg:h-[calc(100vh-180px)] lg:min-h-[480px]">
              <RunPanel chat={chat} blocked={blocked} onOpenRun={setOpenRun} />
            </div>
          </div>
        )
      )}
      {tab === "runs" && name && <RunsTab name={name} onOpenRun={setOpenRun} />}
      {tab === "conversations" && name && <ConversationsTab name={name} activeId={chat.conversationId} onOpen={async (id) => { await chat.open(id); setTab("configure"); }} />}

      {openRun && <RunDrawer runId={openRun} onClose={() => setOpenRun(null)} />}
      {permissions && name && <ObjectAccessDialog open kind="agent" objectId={name} title={name} onClose={() => setPermissions(false)} />}
    </Page>
  );
}
