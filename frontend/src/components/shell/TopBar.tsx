// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Bot, Building2, Cloud, LayoutGrid, PanelLeft, ServerCog, Store, type LucideIcon } from "lucide-react";
import { AI_NAME } from "@/lib/brand";
import UserMenu from "@/components/auth/UserMenu";
import { BrandMark, VyxMark } from "@/components/auth/BrandMark";
import NotificationBell from "@/components/notify/NotificationBell";
import { isEditorRoute } from "@/components/nav";
import { ConfirmationHost } from "@/components/env/ConfirmationHost";
import { ShortcutsHost } from "@/components/help/ShortcutsHost";
import { EnvAccentLine, EnvBanner, useEnvHeaderStyle, EnvPill } from "@/components/env/EnvChrome";
import { EnvSwitcher } from "./EnvSwitcher";
import { GlobalSearch } from "./GlobalSearch";
import { IconButton } from "./IconButton";
import { IconTile, type Hue } from "./IconTile";
import { Menu, type MenuEntry } from "./Menu";
import { useNavLayout } from "./navState";

function AppTile({ icon: Icon, hue }: { icon: LucideIcon; hue: Hue }) {
  return <IconTile icon={<Icon />} hue={hue} />;
}

const APPS: MenuEntry[] = [
  { label: "Lakehouse Studio", description: "Data, SQL and notebooks in one place", icon: <AppTile icon={Store} hue="blue" />, href: "/" },
  { label: AI_NAME, description: "Ask questions about your data", icon: <span className="flex [&_svg]:size-8!"><VyxMark size={32} /></span>, href: "/vyx" },
  { label: "Managed PostgreSQL", description: "Postgres databases for applications", icon: <AppTile icon={Cloud} hue="cyan" />, href: "/compute/postgres" },
  { label: "Apps", description: "Create and manage your apps", icon: <AppTile icon={ServerCog} hue="amber" />, href: "/apps" },
  { label: "Account console", description: "Workspaces, users, metastores and usage", icon: <AppTile icon={Building2} hue="violet" />, href: "/account" },
];

/**
 * The 48px top bar: nav toggle, logo, global search, environment switcher, assistant, app switcher and the account menu.
 * The environment color line and the protection banner are part of the same block, so the layout keeps a single header slot.
 */
export default function TopBar() {
  const path = usePathname();
  const router = useRouter();
  const { collapsed, toggle } = useNavLayout(isEditorRoute(path));
  const envStyle = useEnvHeaderStyle();

  return (
    <>
      <div className="shrink-0">
        <EnvAccentLine />
        <header style={envStyle} className="flex h-12 shrink-0 items-center gap-1 bg-[var(--shell)] px-2 md:grid md:grid-cols-[auto_minmax(0,1fr)_auto] md:gap-2 md:pl-4 md:pr-[14px] lg:grid-cols-[minmax(max-content,1fr)_minmax(0,560px)_minmax(max-content,1fr)]">
          <div className="flex items-center gap-1 max-md:flex-1">
            <IconButton label={collapsed ? "Show navigation" : "Hide navigation"} icon={<PanelLeft />} active={false} aria-expanded={!collapsed} onClick={toggle} className="max-md:size-10" />
            <Link href="/" className="flex items-center gap-2.5 rounded-md p-1 text-[15px] font-semibold tracking-[-0.015em] max-md:p-2" aria-label="Lakehouse Studio home">
              <BrandMark size={24} />
              <span className="whitespace-nowrap max-md:hidden">Lakehouse <span className="font-normal text-[var(--muted)]">Studio</span></span>
            </Link>
            <EnvPill />
          </div>
          <GlobalSearch />
          <div className="flex items-center justify-end md:gap-1">
            <EnvSwitcher />
            <NotificationBell />
            <IconButton label="Assistant" data-tour="assistant" icon={<Bot />} onClick={() => router.push("/playground")} className="max-md:size-10 max-sm:hidden" />
            <Menu align="end" className="w-[299px]" items={APPS} trigger={<IconButton label="Switch apps" data-tour="apps" icon={<LayoutGrid />} tooltip className="max-md:size-10" />} />
            <UserMenu />
          </div>
        </header>
        <EnvBanner />
      </div>
      <ConfirmationHost />
      <ShortcutsHost />
    </>
  );
}
