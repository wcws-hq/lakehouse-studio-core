// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { FileKey2, KeyRound, Settings2 } from "lucide-react";
import { LinkBtn, SettingRow } from "@/components/admin/SettingsShell";
import { Badge } from "@/components/shell";
import { AUTHENTICATION_SETTINGS_HREF, type SsoSummary } from "./SettingsTypes";

/** Read-only summary of single sign-on with a link to where it is configured. */
export default function SettingsSsoCard({ sso }: { sso: SsoSummary }) {
  const saml = sso.saml.filter((c) => c.enabled);
  return (
    <>
      <SettingRow title="OpenID Connect" icon={<KeyRound />} hue={sso.oidc.enabled ? "emerald" : "blue"}
        description={sso.oidc.enabled ? `${sso.oidc.name} (${sso.oidc.issuer})` : "Not configured or turned off."}>
        <Badge tone={sso.oidc.enabled ? "ok" : "neutral"} dot>{sso.oidc.enabled ? "On" : "Off"}</Badge>
      </SettingRow>
      <SettingRow title="SAML 2.0" icon={<FileKey2 />} hue={saml.length > 0 ? "emerald" : "blue"}
        description={sso.saml.length === 0 ? "No connections." : sso.saml.map((c) => `${c.name}${c.enabled ? "" : " (off)"}`).join(", ")}>
        <Badge tone={saml.length > 0 ? "ok" : "neutral"} dot>{saml.length > 0 ? `${saml.length} on` : "Off"}</Badge>
      </SettingRow>
      <SettingRow title="Manage single sign-on" icon={<Settings2 />} hue="violet"
        description="Identity providers are set up in the authentication settings. Users, groups and sign-in methods are shared by every workspace of the account.">
        <LinkBtn href={AUTHENTICATION_SETTINGS_HREF}>Open authentication settings</LinkBtn>
      </SettingRow>
    </>
  );
}
