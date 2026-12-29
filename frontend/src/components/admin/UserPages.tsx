// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { CodeXml, KeyRound, Palette, Rows3, SquareUser, TextCursorInput, WrapText, ListOrdered, Map as MapIcon, Type } from "lucide-react";
import Link from "next/link";
import { ChangeEmailDialog } from "@/components/auth/ChangeEmailDialog";
import { useAuth } from "@/components/auth/session";
import { Badge, Button, Skeleton } from "@/components/shell";
import type { Principal } from "./types";
import LinkedAccountsSection from "./LinkedAccountsSection";
import SecuritySection from "./SecuritySection";
import { Avatar, LinkBtn, Page, Section, SettingRow } from "./SettingsShell";
import { THEME_OPTIONS, useDensityPref, useEditorPrefs, useThemePref, type DensityPref, type ThemePref } from "./prefs";
import { ErrorBanner, Select, Toggle, useFetch } from "./ui";

export function ProfilePage() {
  const me = useFetch<Principal>("/api/settings/whoami");
  const { status } = useAuth();
  const [changingEmail, setChangingEmail] = useState(false);
  const p = me.data;
  return (
    <Page narrow title="Profile" icon={<SquareUser />} iconHue="blue" description="Manage your Lakehouse Studio profile">
      {me.error && <ErrorBanner>{me.error}</ErrorBanner>}
      {!p && !me.error && (
        <div role="status" aria-label="Loading" className="mb-8 flex items-center gap-4 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-5">
          <Skeleton className="size-14 rounded-full" /><div className="flex flex-col gap-2"><Skeleton className="h-4 w-44" /><Skeleton className="h-3 w-32" /></div>
        </div>
      )}
      {p && (
        <>
          <div className="mb-8 flex items-center gap-4 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-5 shadow-[var(--panel-glow)]">
            <Avatar name={p.display_name || p.username} size={56} />
            <div className="min-w-0 flex-1">
              <div className="truncate text-[18px] font-semibold leading-6 tracking-[-0.01em]">{p.display_name || p.username}</div>
              <div className="truncate text-[var(--muted)]">{p.username}</div>
            </div>
            <div className="flex flex-wrap justify-end gap-1.5">{p.roles.map((r) => <Badge key={r.id} tone="info">{r.name}</Badge>)}</div>
          </div>
          <Section title="Account">
            <SettingRow title="Display name" description="Your display name"><span>{p.display_name || p.username}</span></SettingRow>
            <SettingRow title="Email" description="The address you sign in with">
              <span className="flex min-w-0 flex-wrap items-center justify-end gap-x-3 gap-y-1">
                <span className="min-w-0 [overflow-wrap:anywhere]">{p.username}</span>
                {status.mode === "enabled" && <Button size="sm" onClick={() => setChangingEmail(true)}>Change</Button>}
              </span>
            </SettingRow>
            <SettingRow title="Groups" description="Your group memberships">
              <span className="flex flex-wrap justify-end gap-1.5">
                {p.groups.length === 0 && <span className="text-[var(--muted)]">None</span>}
                {p.groups.map((g) => <Link key={g.id} href={`/settings/workspace/identity-and-access/groups/${g.id}`} className="rounded-md"><Badge tone="violet" className="hover:brightness-125">{g.name}</Badge></Link>)}
              </span>
            </SettingRow>
            <SettingRow title="Roles" description="Roles you hold directly">
              <span className="flex flex-wrap justify-end gap-1.5">{p.roles.length === 0 && <span className="text-[var(--muted)]">None</span>}{p.roles.map((r) => <Badge key={r.id} tone="info">{r.name}</Badge>)}</span>
            </SettingRow>
            <SettingRow title="Permissions" description="Everything your roles and groups allow">
              <span className="flex max-w-[360px] flex-wrap justify-end gap-1.5">{(p.permissions ?? []).map((x) => <Badge key={x}>{x}</Badge>)}</span>
            </SettingRow>
          </Section>
        </>
      )}
      {changingEmail && <ChangeEmailDialog onClose={() => setChangingEmail(false)} onChanged={me.reload} />}
      {status.mode === "enabled" && (
        <>
          <div id="security" className="scroll-mt-6"><SecuritySection /></div>
          <LinkedAccountsSection />
        </>
      )}
    </Page>
  );
}

export function PreferencesPage() {
  const [theme, setTheme] = useThemePref();
  const [density, setDensity] = useDensityPref();
  return (
    <Page narrow title="Preferences" icon={<Palette />} iconHue="violet" description="Manage your preferences">
      <Section title="Appearance">
        <SettingRow title="Interface theme" description="Select your interface scheme. Saved in this browser." icon={<Palette />} hue="violet">
          <Select label="Interface theme" className="w-[240px]" value={theme} onChange={(v) => setTheme(v as ThemePref)}
            options={THEME_OPTIONS} />
        </SettingRow>
        <SettingRow title="Table density" description="Row height of tables across the app. Saved in this browser." icon={<Rows3 />} hue="cyan">
          <Select label="Table density" className="w-[240px]" value={density} onChange={(v) => setDensity(v as DensityPref)}
            options={[{ value: "comfortable", label: "Comfortable" }, { value: "dense", label: "Dense" }]} />
        </SettingRow>
      </Section>
    </Page>
  );
}

export function DeveloperPage() {
  const [prefs, setPrefs] = useEditorPrefs();
  return (
    <Page narrow title="Developer" icon={<CodeXml />} iconHue="emerald" description="Manage your development settings">
      <Section>
        <SettingRow title="Access tokens" description="Set up secure authentication to the Lakehouse Studio API using access tokens" icon={<KeyRound />} hue="amber">
          <LinkBtn href="/settings/user/developer/access-tokens">Manage</LinkBtn>
        </SettingRow>
      </Section>
      <Section title="Editor settings">
        <SettingRow title="Font size" description="Text size in the SQL editor and code editors" icon={<Type />} hue="emerald">
          <Select label="Font size" className="w-24" value={String(prefs.fontSize)} onChange={(v) => setPrefs({ ...prefs, fontSize: Number(v) })}
            options={[12, 13, 14, 16, 18, 20].map((n) => ({ value: String(n), label: `${n}px` }))} />
        </SettingRow>
        <SettingRow title="Tab size" description="Spaces inserted for a tab" icon={<TextCursorInput />} hue="emerald">
          <Select label="Tab size" className="w-24" value={String(prefs.tabSize)} onChange={(v) => setPrefs({ ...prefs, tabSize: Number(v) })}
            options={[2, 4, 8].map((n) => ({ value: String(n), label: String(n) }))} />
        </SettingRow>
        <SettingRow title="Word wrap" description="Wrap long lines instead of scrolling horizontally" icon={<WrapText />} hue="emerald">
          <Toggle label="Word wrap" checked={prefs.wordWrap} onChange={(v) => setPrefs({ ...prefs, wordWrap: v })} />
        </SettingRow>
        <SettingRow title="Line numbers" description="Show line numbers in the gutter" icon={<ListOrdered />} hue="emerald">
          <Toggle label="Line numbers" checked={prefs.lineNumbers} onChange={(v) => setPrefs({ ...prefs, lineNumbers: v })} />
        </SettingRow>
        <SettingRow title="Minimap" description="Show a code overview on the right edge of the editor" icon={<MapIcon />} hue="emerald">
          <Toggle label="Minimap" checked={prefs.minimap} onChange={(v) => setPrefs({ ...prefs, minimap: v })} />
        </SettingRow>
      </Section>
    </Page>
  );
}
