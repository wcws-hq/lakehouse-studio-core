// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bell, Bot, Building, Cpu, Download, FileDown, FileText, FolderLock, Gauge, ScrollText, KeyRound, Server, ShieldCheck, ClipboardCheck, Eye, ShieldEllipsis, SlidersHorizontal, UserCheck, UserCog, Users, UsersRound, Palette, Timer } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import type { Group, Principal } from "./types";
import { EditableValue, LinkBtn, LinkCard, Page, Section, SectionSkeleton, SettingRow } from "./SettingsShell";
import { TokenPolicySection } from "./tokens/TokenPolicySection";
import { ErrorBanner, Select, Toggle, useCanReadDirectory, useFetch, useIsAdmin } from "./ui";
import { useWorkspaceSettings, type WorkspaceSettingsState } from "./useWorkspaceSettings";
import { useRoles } from "@/components/rbac/useRbac";
import { refreshCapabilities } from "@/components/shell/useCapabilities";
import { LearnMore } from "@/components/help/LearnMore";

const ID = "/settings/workspace/identity-and-access";

type Settings = WorkspaceSettingsState;

function Loading({ s, rows = 2, children }: { s: Settings; rows?: number; children: ReactNode }) {
  return (
    <>
      {s.error && <ErrorBanner>{s.error}</ErrorBanner>}
      {s.values ? children : !s.error && <SectionSkeleton rows={rows} />}
    </>
  );
}

function numberRow(s: Settings, key: string, title: string, description: string, unit: string, icon: ReactNode, readOnly: boolean) {
  const v = Number(s.values?.[key] ?? 0);
  return (
    <SettingRow title={title} description={description} icon={icon} hue="amber">
      <EditableValue label={title} type="number" readOnly={readOnly} value={String(v)} empty="Not set" onSave={(x) => s.save(key, Number(x), `${title} saved`)} />
      <span className="text-[var(--muted)]">{unit}</span>
    </SettingRow>
  );
}

function SettingToggle({ s, settingKey, title, description, icon, readOnly }: { s: Settings; settingKey: string; title: string; description: string; icon: ReactNode; readOnly: boolean }) {
  const [busy, setBusy] = useState(false);
  const sending = useRef(false); // set at once, so two clicks before the next render send one request
  const change = async (on: boolean) => {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    try {
      await s.save(settingKey, on, `${title} turned ${on ? "on" : "off"}`);
      void refreshCapabilities();
    } catch {
      // api() has already shown why the change was refused
    } finally {
      sending.current = false;
      setBusy(false);
    }
  };
  return (
    <SettingRow title={title} description={description} icon={icon} hue="rose">
      <Toggle label={title} checked={s.values?.[settingKey] !== false} disabled={readOnly || busy} onChange={(on) => void change(on)} />
    </SettingRow>
  );
}

export function AppearancePage() {
  const s = useWorkspaceSettings();
  const isAdmin = useIsAdmin();
  return (
    <Page narrow title="Appearance" icon={<Palette />} iconHue="violet" description="How this workspace presents itself to everyone who signs in.">
      <Loading s={s} rows={1}>
        <Section title="Workspace">
          <SettingRow title="Workspace name" description="Human readable name for your workspace" icon={<Building />} hue="violet">
            <EditableValue label="workspace name" readOnly={!isAdmin} value={String(s.values?.workspace_name ?? "")} empty="Not set" onSave={(v) => s.save("workspace_name", v, "Workspace name saved")} />
          </SettingRow>
        </Section>
      </Loading>
    </Page>
  );
}

export function IdentityAccessPage() {
  const canRead = useCanReadDirectory();
  const users = useFetch<Principal[]>(canRead ? "/api/settings/users" : null);
  const groups = useFetch<Group[]>(canRead ? "/api/settings/groups" : null);
  const sps = useFetch<Principal[]>(canRead ? "/api/settings/service-principals" : null);
  const roles = useRoles();
  return (
    <Page narrow title="Identity and access" icon={<UserCog />} iconHue="blue" description="Who can use this workspace and what each person, group and automation is allowed to do.">
      <Section title="Management and permissions" bare>
        <div className="grid gap-3 md:grid-cols-2">
          <LinkCard href={`${ID}/users`} title="Users" description="Manage users and entitlements" icon={<Users />} hue="blue" count={users.data?.length} />
          <LinkCard href={`${ID}/groups`} title="Groups" description="Manage groups and entitlements" icon={<UsersRound />} hue="violet" count={groups.data?.length} />
          <LinkCard href={`${ID}/service-principals`} title="Service principals" description="Manage service principals and entitlements" icon={<Bot />} hue="cyan" count={sps.data?.length} />
          <LinkCard href={`${ID}/roles`} title="Roles" description="Manage roles and the permissions they grant" icon={<ShieldEllipsis />} hue="amber" count={roles.data?.length} />
          <LinkCard href={`${ID}/assignments`} title="Assignments" description="Who holds which role, where, and until when" icon={<UserCheck />} hue="emerald" />
          <LinkCard href={`${ID}/effective`} title="Effective access" description="What a person can do and who can reach an object" icon={<Eye />} hue="cyan" />
          <LinkCard href={`${ID}/workspace-items`} title="Workspace items" description="Who can see folders, notebooks, queries and dashboards" icon={<FolderLock />} hue="amber" />
          <LinkCard href={`${ID}/reviews`} title="Access reviews" description="Review, export and revoke stale access" icon={<ClipboardCheck />} hue="rose" />
        </div>
      </Section>
    </Page>
  );
}

export function SecurityPage() {
  const s = useWorkspaceSettings();
  const isAdmin = useIsAdmin();
  return (
    <Page narrow title="Security" icon={<ShieldCheck />} iconHue="rose" description={<>Who may sign in and how, and the audit trail. <LearnMore doc="security-guide" anchor="deployment-checklist" /></>}>
      <Loading s={s} rows={4}>
        <Section title="Authentication">
          <SettingRow title="Single sign-on and local passwords" description="Configure OpenID Connect sign-in, role and group mapping, and local passwords" icon={<KeyRound />} hue="rose">
            <LinkBtn href="/settings/workspace/security/authentication">Manage</LinkBtn>
          </SettingRow>
          <SettingRow title="Access token policy" description="Who may generate access tokens, how long they live, and whether they may carry administrator access" icon={<Timer />} hue="amber">
            <LinkBtn href="/settings/workspace/advanced">Manage</LinkBtn>
          </SettingRow>
        </Section>
        <Section title="Downloads and exports">
          <SettingToggle s={s} settingKey="notebooks.export_enabled" title="Notebook exporting" icon={<FileDown />} readOnly={!isAdmin}
            description="Let people export notebooks and download folders of notebooks. When off, the export menus are hidden and the server refuses the request. Opening and editing notebooks is not affected. People see the change after they reload the page." />
          <SettingToggle s={s} settingKey="results.download_enabled" title="Results download" icon={<Download />} readOnly={!isAdmin}
            description="Let people download query, notebook and dashboard results as CSV, Excel, JSON, Parquet or PDF files. When off, the download buttons are hidden and the server refuses the request. Results are still shown on screen. People see the change after they reload the page." />
        </Section>
        <Section title="AI Gateway">
          <SettingToggle s={s} settingKey="gateway.direct_access_enabled" title="Direct model access" icon={<KeyRound />} readOnly={!isAdmin}
            description="Let people call models with virtual keys from their own code. When off, every virtual key is refused and no key can be created or rotated. Playground, Vyx, agents and AI functions keep working, with the same endpoint permissions and quotas. The change applies to the next request." />
        </Section>
        <Section title="Auditing">
          <SettingRow title="Audit log" description="Every change made through the workspace, with who made it" icon={<ScrollText />} hue="cyan">
            <LinkBtn href="/settings/workspace/security/audit-log">View</LinkBtn>
          </SettingRow>
          {numberRow(s, "audit_retention_days", "Audit log retention", "Audit entries older than this are removed only when an administrator purges the audit log", "days", <Timer />, !isAdmin)}
        </Section>
      </Loading>
    </Page>
  );
}

export function ComputePage() {
  const s = useWorkspaceSettings();
  const isAdmin = useIsAdmin();
  const sizes = s.definitions.find((d) => d.key === "warehouse_default_size")?.options ?? [];
  return (
    <Page narrow title="Compute" icon={<Cpu />} iconHue="cyan" description="Defaults for the compute this workspace starts for people.">
      <Loading s={s} rows={4}>
        <Section title="SQL warehouses">
          <SettingRow title="Default warehouse size" description="Size preselected when creating a SQL warehouse" icon={<Server />} hue="cyan">
            <Select label="Default warehouse size" disabled={!isAdmin} className="w-48" value={String(s.values?.warehouse_default_size ?? "")}
              onChange={(v) => void s.save("warehouse_default_size", v, `Default warehouse size set to ${v}`).catch(() => undefined)} options={sizes.map((o) => ({ value: o, label: o }))} />
          </SettingRow>
          {numberRow(s, "warehouse_default_auto_stop_minutes", "Default auto stop", "Idle minutes before a running warehouse stops. 0 disables auto stop", "minutes", <Timer />, !isAdmin)}
          <SettingRow title="SQL warehouses" description="Create, start and stop warehouses" icon={<Server />} hue="blue"><LinkBtn href="/compute/sql-warehouses">Manage</LinkBtn></SettingRow>
        </Section>
        <Section title="Engines">
          <SettingRow title="Compute engines" description="Configure, test, start and stop the engines that run notebooks, jobs and queries" icon={<Cpu />} hue="emerald">
            <LinkBtn href="/engines">Manage</LinkBtn>
          </SettingRow>
        </Section>
        <Section title="Document Intelligence in SQL">
          {numberRow(s, "docintel.sql_concurrency", "Documents at once", "How many documents one ai_extract, ai_classify or ai_parse_document call works on at the same time, and how many model calls the text functions (ai_query, ai_gen, ai_summarize and the others) of one statement make at the same time. A call can ask for fewer, never more", "calls", <Gauge />, !isAdmin)}
          {numberRow(s, "docintel.sql_row_timeout_seconds", "Time limit per document", "A document that takes longer returns an error value with the code timeout and the rest of the query goes on", "seconds", <Timer />, !isAdmin)}
          {numberRow(s, "docintel.sql_max_calls", "Most calls per statement", "Documents or distinct prompts beyond this in one statement return the error code statement_limit (the text functions fail the statement), so a query over a large table cannot spend the daily token limit by accident. Identical rows count once. 0 means no limit", "calls", <FileText />, !isAdmin)}
        </Section>
      </Loading>
    </Page>
  );
}

export function NotificationsPage() {
  return (
    <Page narrow title="Notifications" icon={<Bell />} iconHue="amber" description="Where workspace alerts and job events can be delivered.">
      <Section>
        <SettingRow title="Notification destinations" description="Available when adding notifications to alerts and jobs (job run events, etc.)" icon={<Bell />} hue="amber">
          <LinkBtn href="/settings/workspace/notifications/notification-destinations">Manage</LinkBtn>
        </SettingRow>
      </Section>
    </Page>
  );
}

export function AdvancedPage() {
  return (
    <Page narrow title="Advanced" icon={<SlidersHorizontal />} iconHue="rose" description="Settings that change how every person and tool reaches the API.">
      <TokenPolicySection />
    </Page>
  );
}
