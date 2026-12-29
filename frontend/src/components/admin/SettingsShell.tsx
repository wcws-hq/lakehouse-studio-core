// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import {
  Bell, CodeXml, DatabaseBackup, DatabaseZap, Cpu, FolderLock, Fingerprint, Gauge, KeyRound, Layers, MonitorSmartphone, Palette, Pencil, ClipboardCheck, Eye, ShieldCheck, ShieldEllipsis, ShieldHalf, UserCheck, UsersRound, Bot, SlidersHorizontal, Settings, SquareUser, Users, Webhook, ArrowRight, Scale, Rocket, Terminal,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type KeyboardEvent, type ReactNode } from "react";
import { useMe } from "@/components/rbac/useRbac";
import { Button, IconButton, IconTile, Input, PageHeader, Skeleton, hueColor, toast, type Hue } from "@/components/shell";
import { cx } from "./ui";

type NavItem = { label: string; href: string; icon: LucideIcon; hue: Hue; children?: NavItem[]; /** Permissions that make the page useful; the item shows when the person holds any of them. No list: everyone. */ needs?: string[] };

const IDENTITY_PAGES: NavItem[] = [
  { label: "Users", href: "/settings/workspace/identity-and-access/users", icon: Users, hue: "blue" },
  { label: "Groups", href: "/settings/workspace/identity-and-access/groups", icon: UsersRound, hue: "violet" },
  { label: "Service principals", href: "/settings/workspace/identity-and-access/service-principals", icon: Bot, hue: "cyan" },
  { label: "Roles", href: "/settings/workspace/identity-and-access/roles", icon: ShieldEllipsis, hue: "amber" },
  { label: "Assignments", href: "/settings/workspace/identity-and-access/assignments", icon: UserCheck, hue: "emerald" },
  { label: "Effective access", href: "/settings/workspace/identity-and-access/effective", icon: Eye, hue: "cyan" },
  { label: "Data access", href: "/settings/workspace/identity-and-access/data-access", icon: DatabaseZap, hue: "emerald" },
  { label: "Workspace items", href: "/settings/workspace/identity-and-access/workspace-items", icon: FolderLock, hue: "amber" },
  { label: "Access reviews", href: "/settings/workspace/identity-and-access/reviews", icon: ClipboardCheck, hue: "rose" },
];
const GROUPS: { title: string; items: NavItem[] }[] = [
  { title: "Workspace admin", items: [
    { label: "Appearance", href: "/settings/workspace/appearance", icon: Palette, hue: "violet", needs: ["admin.manage", "account.admin"] },
    { label: "Setup companion", href: "/settings/workspace/setup-companion", icon: Rocket, hue: "violet", needs: ["admin.manage", "onboarding.manage"] },
    { label: "Identity and access", href: "/settings/workspace/identity-and-access", icon: Users, hue: "blue", children: IDENTITY_PAGES, needs: ["admin.manage", "identity.read", "identity.manage"] },
    { label: "Security", href: "/settings/workspace/security", icon: ShieldCheck, hue: "rose", needs: ["admin.manage", "audit.read"] },
    { label: "Compute", href: "/settings/workspace/compute", icon: Cpu, hue: "cyan", needs: ["admin.manage", "warehouses.manage", "engines.manage"] },
    { label: "Compute policies", href: "/settings/compute-policies", icon: ShieldHalf, hue: "cyan", needs: ["admin.manage"] },
    { label: "Environments", href: "/settings/environments", icon: Layers, hue: "emerald", needs: ["admin.manage"] },
    { label: "Code execution", href: "/settings/code-execution", icon: Terminal, hue: "emerald" },
    { label: "Secrets", href: "/settings/secrets", icon: KeyRound, hue: "amber", needs: ["secrets.read", "secrets.manage", "admin.manage"] },
    { label: "Notifications", href: "/settings/workspace/notifications", icon: Bell, hue: "amber", needs: ["admin.manage"] },
    { label: "Webhooks", href: "/settings/webhooks", icon: Webhook, hue: "violet", needs: ["admin.manage"] },
    { label: "AI governance", href: "/settings/ai-governance", icon: Scale, hue: "violet", needs: ["admin.manage", "ai.governance.manage", "ai.activity.read"] },
    { label: "Quotas", href: "/settings/quotas", icon: Gauge, hue: "blue", needs: ["admin.manage"] },
    { label: "Backups", href: "/settings/backups", icon: DatabaseBackup, hue: "emerald", needs: ["admin.manage", "metrics.read"] },
    { label: "Advanced", href: "/settings/workspace/advanced", icon: SlidersHorizontal, hue: "rose", needs: ["admin.manage", "account.admin"] },
  ] },
  { title: "User", items: [
    { label: "Profile", href: "/settings/user/profile", icon: SquareUser, hue: "blue" },
    { label: "Sessions", href: "/settings/user/sessions", icon: MonitorSmartphone, hue: "violet" },
    { label: "Preferences", href: "/settings/user/preferences", icon: SlidersHorizontal, hue: "violet" },
    { label: "Notifications", href: "/settings/user/notifications", icon: Bell, hue: "amber" },
    { label: "Privacy", href: "/settings/user/privacy", icon: Fingerprint, hue: "cyan" },
    { label: "Developer", href: "/settings/user/developer", icon: CodeXml, hue: "emerald" },
  ] },
];

function NavLink({ item, active }: { item: NavItem; active: boolean }) {
  return (
    <Link href={item.href} aria-current={active ? "page" : undefined}
      className={cx("group/nav relative flex h-8 items-center gap-2.5 rounded-md px-2 hover:bg-[var(--hover)]",
        active ? "bg-[var(--nav-active)] font-medium text-[var(--text)] before:absolute before:inset-y-1.5 before:-left-1.5 before:w-0.5 before:rounded-full before:bg-[image:var(--grad-primary)] before:shadow-[0_0_8px_var(--accent)]" : "text-[var(--muted)] hover:text-[var(--text)]")}>
      <item.icon size={16} aria-hidden style={{ color: active ? hueColor(item.hue) : undefined }} className={cx("shrink-0", !active && "group-hover/nav:text-[var(--text)]")} />
      <span className="truncate">{item.label}</span>
    </Link>
  );
}

/** Up and down arrows move between the links of the settings navigation, Home and End jump to the ends. */
function arrowNav(e: KeyboardEvent<HTMLElement>) {
  const keys = ["ArrowDown", "ArrowUp", "Home", "End"];
  if (!keys.includes(e.key)) return;
  const links = [...e.currentTarget.querySelectorAll<HTMLAnchorElement>("a[href]")];
  const at = links.indexOf(document.activeElement as HTMLAnchorElement);
  if (at < 0) return;
  e.preventDefault();
  const next = e.key === "Home" ? 0 : e.key === "End" ? links.length - 1 : Math.max(0, Math.min(links.length - 1, at + (e.key === "ArrowDown" ? 1 : -1)));
  links[next].focus();
}

export default function SettingsShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const me = useMe();
  const held = me.data?.permissions;
  // The admin group waits for the permission list; a page opened by its address still explains what it needs.
  const groups = GROUPS.map((g) => ({ ...g, items: g.items.filter((it) => !it.needs || (held && it.needs.some((n) => held.includes(n)))) })).filter((g) => g.items.length > 0);
  return (
    <div className="flex h-full min-h-0 flex-col text-[13px] leading-5 md:flex-row">
      <nav aria-label="Settings" onKeyDown={arrowNav} className="max-h-[40%] w-full shrink-0 overflow-auto border-b border-[var(--divider)] px-3 pb-6 pt-5 md:max-h-none md:w-[232px] md:border-b-0 md:border-r">
        <div className="mb-5 flex items-center gap-2.5 px-2">
          <IconTile icon={<Settings />} hue="blue" glow />
          <h1 className="text-[18px] font-semibold leading-7 tracking-[-0.02em]">Settings</h1>
        </div>
        {groups.map((g) => (
          <div key={g.title} className="mb-5">
            <div className="mb-1.5 px-2 text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--faint)]">{g.title}</div>
            <ul className="space-y-0.5">
              {g.items.map((it) => {
                const inside = path.startsWith(it.href);
                const active = it.children ? path === it.href : inside;
                return (
                  <li key={it.href}>
                    <NavLink item={it} active={active} />
                    {it.children && inside && (
                      <ul aria-label={it.label} className="ml-4 mt-0.5 space-y-0.5 border-l border-[var(--divider)] pl-2">
                        {it.children.map((c) => <li key={c.href}><NavLink item={c} active={path.startsWith(c.href)} /></li>)}
                      </ul>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </nav>
      <div className="min-h-0 min-w-0 flex-1 overflow-auto">{children}</div>
    </div>
  );
}

export type Crumb = { label: string; href?: string };

/**
 * Page frame: optional breadcrumb, title (with an optional colored icon tile), description and a right-hand action area, then a hairline
 * and the body. `narrow` centres an 820px column.
 */
export function Page({ trail, title, description, right, narrow, icon, iconHue, children }: {
  trail?: Crumb[]; title: string; description?: ReactNode; right?: ReactNode; narrow?: boolean; icon?: ReactNode; iconHue?: Hue; children: ReactNode;
}) {
  return (
    <div className={cx("px-6 pb-16 pt-6", narrow && "mx-auto max-w-[868px]")}>
      <PageHeader title={title} description={description ? <span className="[overflow-wrap:anywhere]">{description}</span> : undefined} actions={right} breadcrumb={trail && trail.length > 0 ? trail : undefined} icon={icon} iconHue={iconHue}
        className="mb-6 border-b border-[var(--divider)] pb-5" />
      <div>{children}</div>
    </div>
  );
}

/** A link that looks like a default button, for "Manage" rows that open a sub page. */
export function LinkBtn({ href, children }: { href: string; children: ReactNode }) {
  return <Button href={href} iconRight={<ArrowRight />}>{children}</Button>;
}

/** A titled block of settings. Rows go in a bordered card; pass `bare` when the body is a table or form that brings its own frame. */
export function Section({ title, description, icon, hue = "blue", bare, actions, children }: {
  title?: string; description?: ReactNode; icon?: ReactNode; hue?: Hue; bare?: boolean; actions?: ReactNode; children: ReactNode;
}) {
  return (
    <section className="mb-8">
      {(title || actions) && (
        <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2">
          {icon && <IconTile icon={icon} hue={hue} />}
          <div className="min-w-[10rem] flex-1">
            {title && <h2 className="text-[16px] font-semibold leading-6 tracking-[-0.01em]">{title}</h2>}
            {description && <p className="text-[var(--muted)]">{description}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </div>
      )}
      {bare ? children : <div className="rounded-lg border border-[var(--line)] bg-[var(--panel)] px-4">{children}</div>}
    </section>
  );
}

/** A labelled setting: optional colored icon, title and help on the left, the control on the right, divider below. */
export function SettingRow({ title, description, children, hint, icon, hue = "blue" }: { title: string; description?: ReactNode; children?: ReactNode; hint?: ReactNode; icon?: ReactNode; hue?: Hue }) {
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-6 border-b border-[var(--divider)] py-4 last:border-b-0 max-sm:grid-cols-1 max-sm:gap-y-3">
      <div className="flex min-w-0 items-center gap-3">
        {icon && <IconTile icon={icon} hue={hue} />}
        <div className="min-w-0">
          <div className="text-[13px] font-medium leading-5">{title}</div>
          {description && <div className="text-[13px] leading-5 text-[var(--muted)] [overflow-wrap:anywhere]">{description}</div>}
          {hint}
        </div>
      </div>
      {children !== undefined && <div className="flex min-w-0 max-w-[28rem] items-center justify-end gap-2 max-sm:max-w-full max-sm:flex-wrap max-sm:justify-start">{children}</div>}
    </div>
  );
}

/** Placeholder card for a section that is still loading. `inside` drops the frame when it already sits in a Section card. */
export function SectionSkeleton({ rows = 3, inside }: { rows?: number; inside?: boolean }) {
  return (
    <div role="status" aria-label="Loading" className={cx(!inside && "rounded-lg border border-[var(--line)] bg-[var(--panel)] px-4")}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="flex items-center justify-between gap-6 border-b border-[var(--divider)] py-4 last:border-b-0">
          <div className="flex flex-1 flex-col gap-2"><Skeleton className="h-3.5 w-40" /><Skeleton className="h-3 w-3/5" /></div>
          <Skeleton className="h-8 w-24" />
        </div>
      ))}
    </div>
  );
}

/** Whole-card link to a sub page, with a colored icon, a description and an optional count. */
export function LinkCard({ href, title, description, icon, hue, count }: { href: string; title: string; description: string; icon: ReactNode; hue: Hue; count?: number | null }) {
  return (
    <Link href={href} className="group/card flex items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4 hover:border-[var(--line-strong)] hover:bg-[var(--surface-3)] hover:shadow-[var(--shadow-card)]">
      <IconTile icon={icon} hue={hue} size="lg" />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="text-[14px] font-semibold">{title}</span>
          {count != null && <span className="rounded-full bg-[var(--tag-bg)] px-1.5 text-[11px] leading-4 text-[var(--muted)]">{count}</span>}
        </div>
        <div className="mt-0.5 text-[var(--muted)]">{description}</div>
      </div>
      <ArrowRight size={16} aria-hidden className="mt-1 shrink-0 text-[var(--faint)] transition-transform group-hover/card:translate-x-0.5 group-hover/card:text-[var(--text)]" />
    </Link>
  );
}

/** Shows a value with a pencil; clicking swaps in an input with Save and Cancel. */
export function EditableValue({ value, empty, label, onSave, type = "text", readOnly }: {
  value: string; empty: string; label: string; onSave: (v: string) => Promise<void>; type?: "text" | "number"; readOnly?: boolean;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function save() {
    if (draft === null) return;
    setBusy(true);
    try { await onSave(draft); setDraft(null); } catch (e) { toast.error(e); } finally { setBusy(false); }
  }
  if (draft === null) {
    return (
      <>
        <span className={cx("min-w-0 [overflow-wrap:anywhere]", !value && "text-[var(--muted)]")}>{value || empty}</span>
        {!readOnly && <IconButton label={`Edit ${label}`} icon={<Pencil />} onClick={() => setDraft(value)} />}
      </>
    );
  }
  return (
    <div className="flex items-center gap-2">
      <Input aria-label={label} type={type} autoFocus value={draft} wrapperClassName="w-56" onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter") void save(); if (e.key === "Escape") setDraft(null); }} />
      <Button variant="primary" loading={busy} onClick={() => void save()}>Save</Button>
      <Button disabled={busy} onClick={() => setDraft(null)}>Cancel</Button>
    </div>
  );
}

/** Table frame shared by the identity pages: toolbar row then a full-width table. */
export function Toolbar({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-center gap-3">
      {children}
      {right && <div className="ml-auto flex items-center gap-2">{right}</div>}
    </div>
  );
}

const initials = (name: string) => name.split(/[\s@._-]+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("") || "?";

/** Round gradient avatar with the initials of a name. */
export function Avatar({ name, size = 28 }: { name: string; size?: number }) {
  return (
    <span aria-hidden style={{ width: size, height: size, fontSize: Math.round(size * 0.38) }}
      className="flex shrink-0 items-center justify-center rounded-full bg-[image:var(--grad-primary)] font-semibold text-[var(--on-grad)]">{initials(name)}</span>
  );
}
