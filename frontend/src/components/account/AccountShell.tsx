// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Activity, ArrowLeft, Building2, Database, Inbox, KeyRound, Landmark, ScrollText, Settings, ShieldCheck, ShieldEllipsis, UserCog, Users, UsersRound, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Button, EmptyState, IconTile, Skeleton, cx, hueColor, type Hue } from "@/components/shell";
import { ErrorBanner } from "@/components/admin/ui";
import { SectionSkeleton } from "@/components/admin/SettingsShell";
import { useAccountMe } from "./useAccount";
import { usePendingCount } from "./AccessRequestsApi";

type NavItem = { label: string; href: string; icon: LucideIcon; hue: Hue; /** Shown to account admins only, with the pending access request count. */ pending?: boolean };

const GROUPS: { title: string; items: NavItem[] }[] = [
  { title: "Workspaces and data", items: [
    { label: "Workspaces", href: "/account/workspaces", icon: Building2, hue: "blue" },
    { label: "Metastores", href: "/account/metastores", icon: Database, hue: "cyan" },
  ] },
  { title: "Identity", items: [
    { label: "Users", href: "/account/users", icon: Users, hue: "blue" },
    { label: "Access requests", href: "/account/access-requests", icon: Inbox, hue: "violet", pending: true },
    { label: "Groups", href: "/account/groups", icon: UsersRound, hue: "violet" },
    { label: "Service principals", href: "/account/service-principals", icon: KeyRound, hue: "amber" },
  ] },
  { title: "Access", items: [
    { label: "Roles", href: "/account/roles", icon: ShieldEllipsis, hue: "amber" },
    { label: "Assignments", href: "/account/assignments", icon: UserCog, hue: "violet" },
  ] },
  { title: "Monitor", items: [
    { label: "Usage and cost", href: "/account/usage", icon: Activity, hue: "emerald" },
    { label: "Audit log", href: "/account/audit", icon: ScrollText, hue: "rose" },
  ] },
  { title: "Account", items: [
    { label: "Settings", href: "/account/settings", icon: Settings, hue: "cyan" },
  ] },
];

/** Left navigation of the account console. A signed-in user who is not an account admin sees a notice instead of the pages (the API refuses them as well). */
export default function AccountShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const { me, error, reload } = useAccountMe();
  const pending = usePendingCount(!!me?.is_account_admin);
  return (
    <div className="flex h-full min-h-0 flex-col text-[13px] leading-5 md:flex-row">
      <nav aria-label="Account console" className="flex max-h-[40%] w-full shrink-0 flex-col overflow-auto border-b border-[var(--divider)] px-3 pb-4 pt-5 md:max-h-none md:w-[232px] md:border-b-0 md:border-r">
        <div className="mb-5 flex items-center gap-2.5 px-2">
          <IconTile icon={<Landmark />} hue="blue" glow />
          <div className="min-w-0">
            <div className="text-[18px] font-semibold leading-6 tracking-[-0.02em]">Account console</div>
            {me ? <div className="truncate text-[12px] leading-4 text-[var(--muted)]" title={me.account_name}>{me.account_name}</div> : <Skeleton className="mt-1 h-3 w-24" />}
          </div>
        </div>
        {GROUPS.map((g) => (
          <div key={g.title} className="mb-5">
            <div className="mb-1.5 px-2 text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--faint)]">{g.title}</div>
            <ul className="space-y-0.5">
              {g.items.filter((it) => !it.pending || me?.is_account_admin).map((it) => {
                const active = path.startsWith(it.href);
                return (
                  <li key={it.href}>
                    <Link href={it.href} aria-current={active ? "page" : undefined}
                      className={cx("group/nav relative flex h-8 items-center gap-2.5 rounded-md px-2 hover:bg-[var(--hover)]",
                        active ? "bg-[var(--nav-active)] font-medium text-[var(--text)] before:absolute before:inset-y-1.5 before:-left-1.5 before:w-0.5 before:rounded-full before:bg-[image:var(--grad-primary)] before:shadow-[0_0_8px_var(--accent)]" : "text-[var(--muted)] hover:text-[var(--text)]")}>
                      <it.icon size={16} aria-hidden style={{ color: active ? hueColor(it.hue) : undefined }} className={cx("shrink-0", !active && "group-hover/nav:text-[var(--text)]")} />
                      <span className="truncate">{it.label}</span>
                      {it.pending && pending !== null && pending > 0 && <span aria-label={`${pending} pending`} className="ml-auto rounded-full bg-[var(--accent-bg)] px-1.5 text-[11px] font-medium leading-4 text-[var(--accent-text)]">{pending}</span>}
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
        <div className="mt-auto border-t border-[var(--divider)] pt-3">
          <Button href="/" variant="ghost" icon={<ArrowLeft />} className="w-full justify-start text-[var(--muted)] hover:text-[var(--text)]">Back to the workspace</Button>
        </div>
      </nav>
      <div className="min-w-0 flex-1 overflow-auto">
        {error ? <div className="p-6"><ErrorBanner onRetry={reload}>{error}</ErrorBanner></div>
          : !me ? <div className="px-6 pt-6"><SectionSkeleton rows={4} /></div>
          : !me.is_account_admin ? <NotAdmin />
          : children}
      </div>
    </div>
  );
}

function NotAdmin() {
  return (
    <EmptyState className="mx-auto mt-16" icon={<IconTile icon={<ShieldCheck />} hue="amber" size="lg" glow className="size-14 rounded-2xl [&_svg]:size-7!" />}
      title="The account console is for account admins"
      description="Workspace admins manage their own workspace under Settings. Ask an account admin to give you the account admin role if you need this page."
      action={<Button href="/settings" variant="primary">Open workspace settings</Button>} />
  );
}
