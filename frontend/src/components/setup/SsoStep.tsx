// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ExternalLink, FileKey2, KeyRound, RefreshCw } from "lucide-react";
import { AUTHENTICATION_SETTINGS_HREF } from "@/components/account/SettingsTypes";
import { Badge, Button, IconTile } from "@/components/shell";
import type { SettingsView, StepCtx } from "./types";
import { BUTTON, Panel, StepFooter } from "./ui";

/** Step 5: what single sign-on is, whether it is on, and a link to the page that configures it (opened in a new tab so the wizard stays). */
export default function SsoStep({ view, ctx }: { view: SettingsView; ctx: StepCtx }) {
  const { oidc, saml } = view.sso;
  const samlOn = saml.filter((c) => c.enabled);
  const any = oidc.enabled || samlOn.length > 0;
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <Panel className="py-3">
          <div className="flex items-center gap-2.5"><IconTile icon={<KeyRound />} hue="blue" /><h3 className="font-semibold">OpenID Connect</h3></div>
          <p className="mt-2 text-[var(--muted)]">A modern sign-in standard. Choose it for providers such as Google Workspace, Microsoft Entra ID, Okta or Keycloak. You paste in an issuer address, a client ID and a secret.</p>
        </Panel>
        <Panel className="py-3">
          <div className="flex items-center gap-2.5"><IconTile icon={<FileKey2 />} hue="violet" /><h3 className="font-semibold">SAML 2.0</h3></div>
          <p className="mt-2 text-[var(--muted)]">The long-standing enterprise standard. Choose it when your identity provider hands out SAML metadata. People can be sent to the right provider from their email domain.</p>
        </Panel>
      </div>

      <Panel>
        <div className="flex items-center justify-between gap-4 border-b border-[var(--divider)] py-3">
          <div className="min-w-0">
            <div className="font-medium">OpenID Connect</div>
            <div className="truncate text-[var(--muted)]">{oidc.enabled ? `${oidc.name} (${oidc.issuer})` : "Not configured or turned off."}</div>
          </div>
          <Badge tone={oidc.enabled ? "ok" : "neutral"} dot>{oidc.enabled ? "On" : "Off"}</Badge>
        </div>
        <div className="flex items-center justify-between gap-4 py-3">
          <div className="min-w-0">
            <div className="font-medium">SAML 2.0</div>
            <div className="truncate text-[var(--muted)]">{saml.length === 0 ? "No connections." : saml.map((c) => `${c.name}${c.enabled ? "" : " (off)"}`).join(", ")}</div>
          </div>
          <Badge tone={samlOn.length > 0 ? "ok" : "neutral"} dot>{samlOn.length > 0 ? `${samlOn.length} on` : "Off"}</Badge>
        </div>
      </Panel>

      <div className="flex flex-wrap items-center gap-2">
        <Button href={AUTHENTICATION_SETTINGS_HREF} target="_blank" rel="noopener" iconRight={<ExternalLink />} className={BUTTON}>Open authentication settings</Button>
        <Button variant="ghost" icon={<RefreshCw />} className={BUTTON} onClick={() => { void ctx.reloadSettings(); }}>Refresh status</Button>
      </div>
      <p className="text-[12px] text-[var(--muted)]">The settings page opens in a new tab, so this wizard stays where it is. Come back and choose Refresh status when you are done. Without single sign-on, people sign in with a password.</p>

      <StepFooter onBack={ctx.back} onSkip={any ? undefined : () => ctx.complete("skipped")} onNext={any ? () => ctx.complete("done") : undefined} />
    </div>
  );
}
