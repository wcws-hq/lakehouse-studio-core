// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useOnboarding } from "@/components/onboarding/OnboardingProvider";
import { ArrowLeftRight, Bot, Bug, CircleHelp, Compass, Info, Keyboard, KeyRound, Landmark, LogOut, Lock, MonitorSmartphone, Rocket, Settings, ShieldCheck, SlidersHorizontal, User } from "lucide-react";
import { Menu, type MenuEntry } from "@/components/shell/Menu";
import { useBelow } from "@/components/shell/navState";
import { useWorkspaceName } from "@/components/shell/useWorkspace";
import { ChangePasswordDialog } from "./ChangePasswordDialog";
import { useAuth } from "./session";
import { openShortcuts } from "@/components/help/ShortcutsHost";
import { AboutDialog } from "@/components/about/AboutDialog";
import { ReportDialog } from "@/components/diagnostics/ReportDialog";

/** Top bar account menu: who you are, profile and preferences, tokens, password and sign out. */
export default function UserMenu() {
  const { status, signOut } = useAuth();
  const workspace = useWorkspaceName();
  const path = usePathname();
  const compact = useBelow("sm");
  const router = useRouter();
  const setup = useOnboarding();
  /** Brings the setup guide back (dock and tips) after it was hidden, and opens it. */
  const reopenGuide = async () => {
    try { await setup.sendTour({ reopen: true }); } catch { /* api() has shown the reason; the guide page still opens */ }
    router.push("/get-started");
  };
  const replayTour = async () => {
    try { await setup.sendTour({ reopen: true }); } catch { return; }
    setup.startRoleTour();
  };
  const [dialog, setDialog] = useState(false);
  const [about, setAbout] = useState(false);
  const [report, setReport] = useState(false);
  const user = status.user;
  if (!user) return null;
  const enabled = status.mode === "enabled";
  const isAccountAdmin = enabled && user.is_account_admin === true;
  const initials = (user.display_name || user.username).split(/[\s@.]+/).map((s) => s.match(/[\p{L}\p{N}]/u)?.[0]).filter((c): c is string => !!c).slice(0, 2).map((c) => c.toUpperCase()).join("");

  const items: MenuEntry[] = [
    { type: "label", label: (
      <span className="block pr-6 text-[13px] text-[var(--text)]">
        <span className="block font-semibold">{user.display_name || user.username}</span>
        <span className="block text-[12px] text-[var(--muted)]">{user.username}</span>
        <span className="block text-[12px] text-[var(--muted)]">Workspace: {workspace}</span>
        <span className="block text-[12px] text-[var(--muted)]">{enabled ? user.roles.join(", ") || "No role" : "Authentication is off (local development)"}</span>
      </span>
    ) },
    { type: "separator" },
    ...(compact ? [{ label: "Assistant", icon: <Bot />, href: "/playground" }] : []), // the top bar has no room for its button
    { label: "Profile", icon: <User />, href: "/settings/user/profile" },
    { label: "Preferences", icon: <SlidersHorizontal />, href: "/settings/user/preferences" },
    ...(enabled ? [
      { label: "Security", icon: <ShieldCheck />, href: "/settings/user/profile#security" },
      { label: "Sessions", icon: <MonitorSmartphone />, href: "/settings/user/sessions" },
    ] : []),
    { label: "Settings", icon: <Settings />, href: "/settings" },
    { type: "separator" as const },
    ...(enabled ? [{ label: "Switch workspace", icon: <ArrowLeftRight />, href: `/workspaces?choose=1&next=${encodeURIComponent(path || "/")}` }] : []),
    ...(isAccountAdmin ? [{ label: "Account console", icon: <Landmark />, href: "/account" }] : []),
    { label: "Access tokens", icon: <KeyRound />, href: "/settings/user/developer/access-tokens" },
    ...(enabled && user.has_password ? [{ label: "Change password", icon: <Lock />, onSelect: () => setDialog(true) }] : []),
    { type: "separator" },
    { label: "Help", icon: <CircleHelp />, href: "/help" },
    { label: "Setup guide", icon: <Rocket />, onSelect: () => { void reopenGuide(); } },
    ...(setup.state?.mode === "role" && setup.state.tour.role_tour ? [{ label: "Product tour", icon: <Compass />, onSelect: () => { void replayTour(); } }] : []),
    { label: "Keyboard shortcuts", icon: <Keyboard />, shortcut: "?", onSelect: openShortcuts },
    { label: "Report a problem", icon: <Bug />, onSelect: () => setReport(true) },
    { label: "About", icon: <Info />, onSelect: () => setAbout(true) },
    ...(enabled ? [{ type: "separator" as const }, { label: "Sign out", icon: <LogOut />, onSelect: () => { signOut(); } }] : []),
  ];

  return (
    <>
      <Menu align="end" className="w-[253px]" items={items} trigger={
        <button type="button" aria-label="Account menu" data-tour="account" title={user.display_name || user.username}
          className="flex size-8 cursor-pointer items-center justify-center rounded p-1 hover:bg-[var(--hover)] max-md:size-10">
          <span className="flex size-6 items-center justify-center rounded-full bg-[image:var(--grad-primary)] text-[11px] font-semibold text-[var(--on-grad)] shadow-[inset_0_0_0_1px_rgba(255,255,255,0.18)]">{initials || "?"}</span>
        </button>} />
      {dialog && <ChangePasswordDialog onClose={() => setDialog(false)} />}
      {about && <AboutDialog onClose={() => setAbout(false)} />}
      {report && <ReportDialog onClose={() => setReport(false)} />}
    </>
  );
}
